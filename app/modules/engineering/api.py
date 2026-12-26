# app/modules/engineering/api.py
from flask import Blueprint, request, jsonify, Response, current_app, send_file, session
from sqlalchemy.sql import text
import csv
import io
import os
import json
import logging
import uuid
from werkzeug.utils import secure_filename
from datetime import datetime, timedelta
from app.core.context_processors import INDUSTRY_DATA
from app.core.date_helpers import format_date
from app.modules.auth import verify_password  # noqa: F401 — Playbook G5 (uniform import)
from app.core.csv_io import read_csv_upload, upsert_row, write_csv_response
from app.core.fx import convert_amount, get_irr_rate, normalize_currency


logging.basicConfig()
logging.getLogger('sqlalchemy.engine').setLevel(logging.INFO)

api_bp = Blueprint('bom_api', __name__, url_prefix='/api/bom')


def get_engine():
    return current_app.extensions['sqlalchemy'].engine


def _new_id():
    return str(uuid.uuid4()).upper()


def _tenant_id():
    """Current tenant (0 means super-admin scope)."""
    return session.get('tenant_id', 1)


# ==================== HELPER FUNCTIONS ====================

def get_today_key():
    """Return today's DateKey as integer (YYYYMMDD)."""
    return int(datetime.now().strftime('%Y%m%d'))


def _date_key_from_value(value):
    """Best-effort YYYYMMDD integer from a DateKey or an ISO date string."""
    if value in (None, ''):
        return None
    digits = ''.join(ch for ch in str(value).strip()[:10] if ch.isdigit())
    if len(digits) >= 8:
        try:
            return int(digits[:8])
        except ValueError:
            return None
    return None


def _format_doc_date(value):
    """Format a stored date/datetime using the active calendar."""
    if value in (None, ''):
        return None
    key = _date_key_from_value(value)
    if key:
        return format_date(key)
    return str(value)


def get_industry_and_project(req):
    """Get industry and project from session/request for consistent filtering."""
    industry = session.get('demo_industry', 'valve')
    project_id = req.args.get('project_id', '')
    if not project_id or project_id == '':
        project_id = session.get('current_project_id', 'All')
    return industry, project_id


def get_products_for_selector(req):
    industry = session.get('demo_industry', 'valve')
    project_id = req.args.get('project_id') or session.get('current_project_id', 'All')

    engine = get_engine()
    query = """
        SELECT DISTINCT p.ProductId, p.descEnglish,
               CASE WHEN EXISTS (SELECT 1 FROM t_BOM WHERE ParentProductID = p.ProductId) THEN 1 ELSE 0 END as hasBom
        FROM t_Product p
        WHERE (p.DemoIndustryCode = :industry OR p.DemoIndustryCode IS NULL)
    """
    params = {'industry': industry}

    if project_id and project_id not in ('All', ''):
        project_list = [x.strip() for x in project_id.split(',') if x.strip()]
        placeholders = ','.join([f':p{i}' for i in range(len(project_list))])
        query += f" AND p.ProductId IN (SELECT ProductID FROM t_ProjectProducts WHERE ProjectID IN ({placeholders}))"
        for i, pid in enumerate(project_list):
            params[f'p{i}'] = pid

    query += " ORDER BY p.descEnglish"

    with engine.connect() as conn:
        rows = conn.execute(text(query), params).fetchall()
        return [{'ProductID': r[0], 'ProductName': r[1], 'hasBom': bool(r[2])} for r in rows]


def get_bom_stats():
    """Get BOM statistics without project filter (global stats)."""
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    stats = {}
    with engine.connect() as conn:
        total = conn.execute(
            text("SELECT COUNT(*) FROM t_BOM WHERE ObsoleteDateKey IS NULL "
                 "AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)"),
            {'industry': industry}
        ).fetchone()[0]
        stats['totalComponents'] = total

        where_used = conn.execute(
            text("SELECT COUNT(DISTINCT ParentProductID) FROM t_BOM "
                 "WHERE (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)"),
            {'industry': industry}
        ).fetchone()[0]
        stats['whereUsedRefs'] = where_used

        pending_ecos = conn.execute(
            text("SELECT COUNT(*) FROM t_ECO WHERE Status IN ('Draft', 'Review') "
                 "AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)"),
            {'industry': industry}
        ).fetchone()[0]
        stats['pendingECOs'] = pending_ecos

        locked_docs = conn.execute(
            text("SELECT COUNT(*) FROM t_EngineeringDocument "
                 "WHERE CheckedOutBy IS NOT NULL "
                 "AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)"),
            {'industry': industry}
        ).fetchone()[0]
        stats['lockedDocuments'] = locked_docs
    return stats


# ==================== PRODUCT CATEGORIES ====================

@api_bp.route('/categories')
def get_categories():
    industry = session.get('demo_industry', 'valve')
    active_only = request.args.get('active_only') == 'true'

    engine = get_engine()
    query = """
        SELECT CategoryID, CategoryCode, CategoryName, Description,
               HasEngineeringParameters, ParameterTableSuffix, IsActive,
               CategoryNameLocal, DescriptionLocal
        FROM t_ProductCategory
        WHERE DemoIndustryCode = :industry
    """
    params = {'industry': industry}
    if active_only:
        query += " AND IsActive = '1'"
    query += " ORDER BY CategoryCode"

    with engine.connect() as conn:
        rows = conn.execute(text(query), params).fetchall()
        categories = [{
            'categoryId': r[0],
            'categoryCode': r[1],
            'categoryName': r[2],
            'description': r[3],
            'hasParameters': str(r[4]) == '1' if r[4] is not None else False,
            'parameterTableSuffix': r[5],
            'isActive': str(r[6]) == '1' if r[6] is not None else False,
            'categoryNameLocal': r[7],
            'descriptionLocal': r[8]
        } for r in rows]
    return jsonify(categories)


@api_bp.route('/categories/stats')
def category_stats():
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    with engine.connect() as conn:
        total = conn.execute(text("SELECT COUNT(*) FROM t_ProductCategory WHERE DemoIndustryCode = :industry"), {'industry': industry}).fetchone()[0]
        active = conn.execute(text("SELECT COUNT(*) FROM t_ProductCategory WHERE DemoIndustryCode = :industry AND IsActive = '1'"), {'industry': industry}).fetchone()[0]
        with_params = conn.execute(text("SELECT COUNT(*) FROM t_ProductCategory WHERE DemoIndustryCode = :industry AND HasEngineeringParameters = '1'"), {'industry': industry}).fetchone()[0]
    return jsonify({'totalCategories': total, 'activeCategories': active, 'withParameters': with_params})


@api_bp.route('/categories', methods=['POST'])
def create_category():
    data = request.json
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    try:
        with engine.connect() as conn:
            new_id = _new_id()
            today_key = str(get_today_key())
            conn.execute(text("""
                INSERT INTO t_ProductCategory (
                    CategoryID, CategoryCode, CategoryName, Description, HasEngineeringParameters,
                    ParameterTableSuffix, IsActive, DemoIndustryCode,
                    CategoryNameLocal, DescriptionLocal, CreatedDateKey, ModifiedDateKey
                ) VALUES (
                    :cid, :code, :name, :desc, :has_params,
                    :suffix, :active, :industry,
                    :name_local, :desc_local, :datekey, :datekey
                )
            """), {
                'cid': new_id,
                'code': data['categoryCode'],
                'name': data['categoryName'],
                'desc': data.get('description', ''),
                'has_params': '1' if data.get('hasEngineeringParameters') else '0',
                'suffix': data.get('parameterTableSuffix', ''),
                'active': '1' if data.get('isActive') else '0',
                'industry': industry,
                'name_local': data.get('categoryNameLocal', ''),
                'desc_local': data.get('descriptionLocal', ''),
                'datekey': today_key
            })
            conn.commit()
        return jsonify({'success': True, 'categoryId': new_id})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/categories/<string:code>', methods=['PUT'])
def update_category(code):
    data = request.json
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text("""
                UPDATE t_ProductCategory SET
                    CategoryName = :name,
                    Description = :desc,
                    HasEngineeringParameters = :has_params,
                    ParameterTableSuffix = :suffix,
                    IsActive = :active,
                    CategoryNameLocal = :name_local,
                    DescriptionLocal = :desc_local,
                    ModifiedDateKey = :datekey
                WHERE CategoryCode = :code
            """), {
                'code': code,
                'name': data['categoryName'],
                'desc': data.get('description', ''),
                'has_params': '1' if data.get('hasEngineeringParameters') else '0',
                'suffix': data.get('parameterTableSuffix', ''),
                'active': '1' if data.get('isActive') else '0',
                'name_local': data.get('categoryNameLocal', ''),
                'desc_local': data.get('descriptionLocal', ''),
                'datekey': str(get_today_key())
            })
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/categories/<string:code>', methods=['DELETE'])
def delete_category(code):
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text("DELETE FROM t_ProductCategory WHERE CategoryCode = :code"), {'code': code})
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/categories/import', methods=['POST'])
def import_categories_csv():
    file = request.files.get('file')
    if not file:
        return jsonify({'error': 'No file'}), 400
    stream = io.StringIO(file.stream.read().decode('UTF8'), newline=None)
    reader = csv.DictReader(stream)
    engine = get_engine()
    industry = session.get('demo_industry', 'valve')
    today_key = str(get_today_key())
    with engine.connect() as conn:
        for row in reader:
            code = row.get('CategoryCode', '')
            if not code:
                continue
            exists = conn.execute(
                text("SELECT CategoryID FROM t_ProductCategory WHERE CategoryCode = :code"),
                {'code': code}
            ).fetchone()
            if exists:
                continue
            conn.execute(text("""
                INSERT INTO t_ProductCategory (
                    CategoryID, CategoryCode, CategoryName, Description, HasEngineeringParameters,
                    ParameterTableSuffix, IsActive, DemoIndustryCode,
                    CategoryNameLocal, DescriptionLocal, CreatedDateKey, ModifiedDateKey
                ) VALUES (
                    :cid, :code, :name, :desc, :has_params,
                    :suffix, :active, :industry,
                    :name_local, :desc_local, :datekey, :datekey
                )
            """), {
                'cid': _new_id(),
                'code': code,
                'name': row.get('CategoryName', ''),
                'desc': row.get('Description', ''),
                'has_params': '1' if str(row.get('HasEngineeringParameters', '0')).lower() in ('1', 'true', 'yes') else '0',
                'suffix': row.get('ParameterTableSuffix', ''),
                'active': '1' if str(row.get('IsActive', '1')).lower() in ('1', 'true', 'yes') else '0',
                'industry': industry,
                'name_local': row.get('CategoryNameLocal', ''),
                'desc_local': row.get('DescriptionLocal', ''),
                'datekey': today_key
            })
        conn.commit()
    return jsonify({'success': True})


@api_bp.route('/categories/export')
def export_categories_csv():
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT CategoryCode, CategoryName, Description, HasEngineeringParameters,
                   ParameterTableSuffix, IsActive, CategoryNameLocal, DescriptionLocal
            FROM t_ProductCategory
            WHERE DemoIndustryCode = :industry
            ORDER BY CategoryCode
        """), {'industry': industry}).fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['CategoryCode', 'CategoryName', 'Description', 'HasEngineeringParameters',
                     'ParameterTableSuffix', 'IsActive', 'CategoryNameLocal', 'DescriptionLocal'])
    for r in rows:
        writer.writerow(list(r))
    response = Response(output.getvalue(), mimetype='text/csv')
    response.headers['Content-Disposition'] = 'attachment; filename=product_categories.csv'
    return response


# ==================== ENGINEERING PARAMETERS ====================

@api_bp.route('/parameters')
def get_parameters():
    tenant_id = session.get('tenant_id', 1)
    category = request.args.get('category')
    param_type = request.args.get('type')
    status = request.args.get('status')
    required = request.args.get('required')
    lang = session.get('lang', 'en')

    engine = get_engine()
    query = """
        SELECT DefinitionID, CategoryCode, ParameterCode, ParameterName,
               ParameterType, Unit, IsClientInput, IsCalculated,
               DefaultValue, ValidationRules, DisplayOrder, IsActive,
               ParameterNameLocal
        FROM t_EngineeringParameterDefinition
        WHERE (TenantID = :tenant_id OR :tenant_id = 0)
    """
    params = {'tenant_id': tenant_id}

    if category:
        query += " AND CategoryCode = :category"
        params['category'] = category
    if param_type:
        query += " AND ParameterType = :type"
        params['type'] = param_type
    if status == 'Active':
        query += " AND IsActive = '1'"
    elif status == 'Inactive':
        query += " AND IsActive = '0'"
    if required == 'true':
        query += " AND IsClientInput = '1'"
    elif required == 'false':
        query += " AND IsClientInput = '0'"

    query += " ORDER BY CategoryCode, DisplayOrder"

    with engine.connect() as conn:
        rows = conn.execute(text(query), params).fetchall()
        parameters = []
        for r in rows:
            display_name = r[3]
            if lang == 'fa' and r[12] and str(r[12]).strip():
                display_name = r[12]

            parameters.append({
                'definitionId': r[0],
                'categoryCode': r[1],
                'parameterCode': r[2],
                'parameterName': display_name,
                'parameterType': r[4],
                'unit': r[5],
                'isClientInput': str(r[6]) == '1' if r[6] is not None else False,
                'isCalculated': str(r[7]) == '1' if r[7] is not None else False,
                'defaultValue': r[8],
                'validationRules': r[9],
                'displayOrder': r[10],
                'isActive': str(r[11]) == '1' if r[11] is not None else False,
                'parameterNameLocal': r[12]
            })
    return jsonify(parameters)


@api_bp.route('/parameters/stats')
def parameter_stats():
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    with engine.connect() as conn:
        total = conn.execute(text("SELECT COUNT(*) FROM t_EngineeringParameterDefinition WHERE DemoIndustryCode = :industry"), {'industry': industry}).fetchone()[0]
        active = conn.execute(text("SELECT COUNT(*) FROM t_EngineeringParameterDefinition WHERE DemoIndustryCode = :industry AND IsActive = '1'"), {'industry': industry}).fetchone()[0]
        by_category = conn.execute(text("""
            SELECT CategoryCode, COUNT(*) as count 
            FROM t_EngineeringParameterDefinition 
            WHERE DemoIndustryCode = :industry 
            GROUP BY CategoryCode
        """), {'industry': industry}).fetchall()
        by_type = conn.execute(text("""
            SELECT ParameterType, COUNT(*) as count 
            FROM t_EngineeringParameterDefinition 
            WHERE DemoIndustryCode = :industry 
            GROUP BY ParameterType
        """), {'industry': industry}).fetchall()
    return jsonify({
        'totalParameters': total,
        'activeParameters': active,
        'byCategory': [{'category': r[0], 'count': r[1]} for r in by_category],
        'byType': [{'type': r[0], 'count': r[1]} for r in by_type]
    })


@api_bp.route('/parameters', methods=['POST'])
def create_parameter():
    data = request.json
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    try:
        with engine.connect() as conn:
            new_id = _new_id()
            today_key = str(get_today_key())
            conn.execute(text("""
                INSERT INTO t_EngineeringParameterDefinition (
                    DefinitionID, CategoryCode, ParameterCode, ParameterName, ParameterType,
                    Unit, IsClientInput, IsCalculated, DefaultValue,
                    ValidationRules, DisplayOrder, IsActive,
                    ParameterNameLocal, DemoIndustryCode, CreatedDateKey, ModifiedDateKey
                ) VALUES (
                    :did, :category, :code, :name, :type,
                    :unit, :client, :calc, :default_val,
                    :validation, :order, :active,
                    :name_local, :industry, :datekey, :datekey
                )
            """), {
                'did': new_id,
                'category': data['categoryCode'],
                'code': data['parameterCode'],
                'name': data['parameterName'],
                'type': data['parameterType'],
                'unit': data.get('unit', ''),
                'client': '1' if data.get('isClientInput') else '0',
                'calc': '1' if data.get('isCalculated') else '0',
                'default_val': data.get('defaultValue', ''),
                'validation': data.get('validationRules', ''),
                'order': str(data.get('displayOrder', 0)),
                'active': '1' if data.get('isActive') else '0',
                'name_local': data.get('parameterNameLocal', ''),
                'industry': industry,
                'datekey': today_key
            })
            conn.commit()
        return jsonify({'success': True, 'definitionId': new_id})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/parameters/<string:def_id>', methods=['PUT'])
def update_parameter(def_id):
    data = request.json
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text("""
                UPDATE t_EngineeringParameterDefinition SET
                    CategoryCode = :category,
                    ParameterName = :name,
                    ParameterType = :type,
                    Unit = :unit,
                    IsClientInput = :client,
                    IsCalculated = :calc,
                    DefaultValue = :default_val,
                    ValidationRules = :validation,
                    DisplayOrder = :order,
                    IsActive = :active,
                    ParameterNameLocal = :name_local,
                    ModifiedDateKey = :datekey
                WHERE DefinitionID = :id
            """), {
                'id': def_id,
                'category': data['categoryCode'],
                'name': data['parameterName'],
                'type': data['parameterType'],
                'unit': data.get('unit', ''),
                'client': '1' if data.get('isClientInput') else '0',
                'calc': '1' if data.get('isCalculated') else '0',
                'default_val': data.get('defaultValue', ''),
                'validation': data.get('validationRules', ''),
                'order': str(data.get('displayOrder', 0)),
                'active': '1' if data.get('isActive') else '0',
                'name_local': data.get('parameterNameLocal', ''),
                'datekey': str(get_today_key())
            })
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/parameters/<string:def_id>', methods=['DELETE'])
def delete_parameter(def_id):
    engine = get_engine()
    try:
        with engine.connect() as conn:
            used = conn.execute(
                text("SELECT COUNT(*) FROM t_EngineeringParameterValue WHERE ParameterCode = "
                     "(SELECT ParameterCode FROM t_EngineeringParameterDefinition WHERE DefinitionID = :id)"),
                {'id': def_id}
            ).fetchone()[0]
            if used > 0:
                return jsonify({'error': 'Parameter is in use and cannot be deleted'}), 400
            conn.execute(text("DELETE FROM t_EngineeringParameterDefinition WHERE DefinitionID = :id"), {'id': def_id})
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/parameters/types')
def get_parameter_types():
    return jsonify(['String', 'Number', 'Boolean', 'Date', 'List'])


@api_bp.route('/parameters/by-category/<string:category_code>')
def get_parameters_by_category(category_code):
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT ParameterCode, ParameterName, ParameterType, Unit, DisplayOrder, IsActive
            FROM t_EngineeringParameterDefinition
            WHERE CategoryCode = :category AND DemoIndustryCode = :industry
            ORDER BY DisplayOrder
        """), {'category': category_code, 'industry': industry}).fetchall()
        return jsonify([{
            'parameterCode': r[0],
            'parameterName': r[1],
            'parameterType': r[2],
            'unit': r[3],
            'displayOrder': r[4],
            'isActive': str(r[5]) == '1' if r[5] is not None else False
        } for r in rows])


# ==================== ENGINEERING PARAMETERS — CSV I/O ====================

@api_bp.route('/parameters/import', methods=['POST'])
def import_parameters_csv():
    file = request.files.get('file')
    if not file:
        return jsonify({'success': False, 'error': 'No file uploaded'}), 400

    tenant_id = session.get('tenant_id', 1)
    if tenant_id == 0:
        return jsonify({
            'success': False,
            'error': 'Super Admin cannot import data. Switch to a specific tenant first.'
        }), 400

    try:
        reader, encoding, delimiter = read_csv_upload(file)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400

    today_key = str(get_today_key())
    engine = get_engine()
    inserted = updated = skipped = 0
    errors = []

    def _flag(v, default='0'):
        if v is None:
            return default
        s = str(v).strip().lower()
        if s in ('1', 'true', 'yes', 'y'):
            return '1'
        if s in ('0', 'false', 'no', 'n', ''):
            return '0'
        return default

    with engine.connect() as conn:
        for line_no, row in enumerate(reader, start=2):
            try:
                category_code  = (row.get('CategoryCode') or '').strip()
                parameter_code = (row.get('ParameterCode') or '').strip()
                if not category_code or not parameter_code:
                    skipped += 1
                    continue

                data = {
                    'ParameterName':      (row.get('ParameterName') or '').strip(),
                    'ParameterNameLocal': (row.get('ParameterNameLocal') or '').strip(),
                    'ParameterType':      (row.get('ParameterType') or 'String').strip() or 'String',
                    'Unit':               (row.get('Unit') or '').strip(),
                    'IsClientInput':      _flag(row.get('IsClientInput'), '0'),
                    'IsCalculated':       _flag(row.get('IsCalculated'), '0'),
                    'DefaultValue':       (row.get('DefaultValue') or '').strip(),
                    'ValidationRules':    (row.get('ValidationRules') or '').strip(),
                    'DisplayOrder':       str(int(float(row.get('DisplayOrder') or 0))),
                    'IsActive':           _flag(row.get('IsActive'), '1'),
                    'ModifiedDateKey':    today_key,
                }

                existed = conn.execute(
                    text("SELECT COUNT(*) FROM t_EngineeringParameterDefinition "
                         "WHERE CategoryCode = :c AND ParameterCode = :p AND TenantID = :t"),
                    {'c': category_code, 'p': parameter_code, 't': tenant_id}
                ).scalar() or 0
                if not existed:
                    data['DefinitionID'] = _new_id()
                    data['CreatedDateKey'] = today_key

                result = upsert_row(
                    conn,
                    't_EngineeringParameterDefinition',
                    {'CategoryCode': category_code, 'ParameterCode': parameter_code},
                    data,
                    tenant_id=tenant_id,
                )
                if result == 'inserted':
                    inserted += 1
                else:
                    updated += 1

            except Exception as e:
                errors.append(f'Line {line_no}: {str(e)}')

        conn.commit()

    return jsonify({
        'success': True,
        'inserted': inserted,
        'updated': updated,
        'skipped': skipped,
        'errors': errors,
        'encoding': encoding,
        'delimiter': delimiter,
    })


@api_bp.route('/parameters/export')
def export_parameters_csv():
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()

    query = """
        SELECT CategoryCode, ParameterCode, ParameterName, ParameterNameLocal,
               ParameterType, Unit, IsClientInput, IsCalculated,
               DefaultValue, ValidationRules, DisplayOrder, IsActive
        FROM t_EngineeringParameterDefinition
    """
    params = {}
    if tenant_id != 0:
        query += " WHERE TenantID = :tenant_id"
        params['tenant_id'] = tenant_id
    query += " ORDER BY CategoryCode, DisplayOrder, ParameterCode"

    with engine.connect() as conn:
        rows = conn.execute(text(query), params).fetchall()

    return write_csv_response(
        rows,
        ['CategoryCode', 'ParameterCode', 'ParameterName', 'ParameterNameLocal',
         'ParameterType', 'Unit', 'IsClientInput', 'IsCalculated',
         'DefaultValue', 'ValidationRules', 'DisplayOrder', 'IsActive'],
        'engineering_parameters.csv',
    )


# ==================== ROUTINGS & WORK INSTRUCTIONS ====================

@api_bp.route('/routings')
def get_routings():
    tenant_id = session.get('tenant_id', 1)
    product_id = request.args.get('product_id')
    status = request.args.get('status')

    engine = get_engine()
    query = """
        SELECT r.rowid as RoutingID, r.ProductID,
               p.descEnglish as ProductName, p.descFarsi as ProductNameLocal,
               r.WorkCenterID,
               wc.Name as WorkCenterName, wc.NameLocal as WorkCenterNameLocal,
               r.OperationSequence, r.SetupTimeHours,
               r.RunTimeHoursPerUnit, r.QueueTimeHours, r.MoveTimeHours,
               r.EffectivityDateKey, r.ObsoleteDateKey, r.IsExternal,
               r.SourcingType, r.IsActive,
               COUNT(i.InstructionID) as InstructionCount,
               (CAST(r.SetupTimeHours AS DECIMAL(18,4))
                + CAST(r.RunTimeHoursPerUnit AS DECIMAL(18,4))
                + CAST(r.QueueTimeHours AS DECIMAL(18,4))
                + CAST(r.MoveTimeHours AS DECIMAL(18,4))) as TotalTime
        FROM t_WorkCenterRouting r
        JOIN t_Product p ON r.ProductID = p.ProductId
        LEFT JOIN t_WorkCenter wc ON r.WorkCenterID = wc.WorkCenterID
        LEFT JOIN t_WorkInstructions i ON r.rowid = i.RoutingID AND i.IsActive = '1'
        WHERE (p.TenantID = :tenant_id OR :tenant_id = 0)
    """
    params = {'tenant_id': tenant_id}

    if product_id:
        query += " AND r.ProductID = :product"
        params['product'] = product_id
    if status == 'Active':
        query += " AND r.IsActive = '1'"
    elif status == 'Inactive':
        query += " AND r.IsActive = '0'"

    query += """
        GROUP BY 
            r.rowid, r.ProductID, p.descEnglish, p.descFarsi,
            r.WorkCenterID, wc.Name, wc.NameLocal,
            r.OperationSequence, r.SetupTimeHours,
            r.RunTimeHoursPerUnit, r.QueueTimeHours, r.MoveTimeHours,
            r.EffectivityDateKey, r.ObsoleteDateKey, r.IsExternal,
            r.SourcingType, r.IsActive
        ORDER BY p.descEnglish, r.OperationSequence
    """

    with engine.connect() as conn:
        rows = conn.execute(text(query), params).fetchall()
        routings = [{
            'routingId': r[0],
            'productId': r[1],
            'productName': r[2],
            'productNameLocal': r[3],
            'workCenterId': r[4],
            'workCenterName': r[5],
            'workCenterNameLocal': r[6],
            'operationSequence': r[7],
            'setupTimeHours': float(r[8]) if r[8] else 0,
            'runTimeHoursPerUnit': float(r[9]) if r[9] else 0,
            'queueTimeHours': float(r[10]) if r[10] else 0,
            'moveTimeHours': float(r[11]) if r[11] else 0,
            'effectivityDateKey': r[12],
            'obsoleteDateKey': r[13],
            'isExternal': str(r[14]) == '1' if r[14] is not None else False,
            'sourcingType': r[15],
            'isActive': str(r[16]) == '1' if r[16] is not None else False,
            'instructionCount': r[17] or 0,
            'totalTime': float(r[18]) if r[18] else 0
        } for r in rows]
    return jsonify(routings)


@api_bp.route('/routings/<string:routing_id>')
def get_routing_detail(routing_id):
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT r.rowid, r.ProductID, p.descEnglish, r.WorkCenterID, wc.Name,
                   r.OperationSequence, r.SetupTimeHours, r.RunTimeHoursPerUnit,
                   r.QueueTimeHours, r.MoveTimeHours, r.SourcingType, r.IsActive
            FROM t_WorkCenterRouting r
            JOIN t_Product p ON r.ProductID = p.ProductId
            LEFT JOIN t_WorkCenter wc ON r.WorkCenterID = wc.WorkCenterID
            WHERE r.rowid = :id
        """), {'id': routing_id}).fetchone()
        if not row:
            return jsonify({'error': 'Routing not found'}), 404
        return jsonify({
            'routingId': row[0],
            'productId': row[1],
            'productName': row[2],
            'workCenterId': row[3],
            'workCenterName': row[4],
            'operationSequence': row[5],
            'setupTimeHours': float(row[6]) if row[6] else 0,
            'runTimeHoursPerUnit': float(row[7]) if row[7] else 0,
            'queueTimeHours': float(row[8]) if row[8] else 0,
            'moveTimeHours': float(row[9]) if row[9] else 0,
            'sourcingType': row[10],
            'isActive': str(row[11]) == '1' if row[11] is not None else False
        })


@api_bp.route('/routings/stats')
def routing_stats():
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    with engine.connect() as conn:
        total = conn.execute(text("""
            SELECT COUNT(*) FROM t_WorkCenterRouting r
            JOIN t_Product p ON r.ProductID = p.ProductId
            WHERE (p.DemoIndustryCode = :industry OR p.DemoIndustryCode IS NULL)
        """), {'industry': industry}).fetchone()[0]
        active = conn.execute(text("""
            SELECT COUNT(*) FROM t_WorkCenterRouting r
            JOIN t_Product p ON r.ProductID = p.ProductId
            WHERE (p.DemoIndustryCode = :industry OR p.DemoIndustryCode IS NULL) AND r.IsActive = '1'
        """), {'industry': industry}).fetchone()[0]
        inactive = conn.execute(text("""
            SELECT COUNT(*) FROM t_WorkCenterRouting r
            JOIN t_Product p ON r.ProductID = p.ProductId
            WHERE (p.DemoIndustryCode = :industry OR p.DemoIndustryCode IS NULL) AND r.IsActive = '0'
        """), {'industry': industry}).fetchone()[0]
    return jsonify({
        'totalRoutings': total,
        'activeRoutings': active,
        'inactiveRoutings': inactive
    })


@api_bp.route('/routings', methods=['POST'])
def create_routing():
    data = request.json
    engine = get_engine()
    try:
        with engine.connect() as conn:
            new_id = _new_id()
            conn.execute(text("""
                INSERT INTO t_WorkCenterRouting (
                    rowid, ProductID, WorkCenterID, OperationSequence,
                    SetupTimeHours, RunTimeHoursPerUnit, QueueTimeHours, MoveTimeHours,
                    SourcingType, IsActive, EffectiveDateKey
                ) VALUES (
                    :rid, :product, :workcenter, :seq,
                    :setup, :run, :queue, :move,
                    :sourcing, :active, :datekey
                )
            """), {
                'rid': new_id,
                'product': data['productId'],
                'workcenter': data['workCenterId'],
                'seq': int(data.get('operationSequence', 10)),
                'setup': float(data.get('setupTimeHours', 0)),
                'run': float(data.get('runTimeHoursPerUnit', 0)),
                'queue': float(data.get('queueTimeHours', 0)),
                'move': float(data.get('moveTimeHours', 0)),
                'sourcing': data.get('sourcingType', 'Make'),
                'active': '1' if data.get('isActive') else '0',
                'datekey': get_today_key()
            })
            conn.commit()
        return jsonify({'success': True, 'routingId': new_id})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/routings/<string:routing_id>', methods=['PUT'])
def update_routing(routing_id):
    data = request.json
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text("""
                UPDATE t_WorkCenterRouting SET
                    ProductID = :product,
                    WorkCenterID = :workcenter,
                    OperationSequence = :seq,
                    SetupTimeHours = :setup,
                    RunTimeHoursPerUnit = :run,
                    QueueTimeHours = :queue,
                    MoveTimeHours = :move,
                    SourcingType = :sourcing,
                    IsActive = :active
                WHERE rowid = :id
            """), {
                'id': routing_id,
                'product': data['productId'],
                'workcenter': data['workCenterId'],
                'seq': int(data.get('operationSequence', 10)),
                'setup': float(data.get('setupTimeHours', 0)),
                'run': float(data.get('runTimeHoursPerUnit', 0)),
                'queue': float(data.get('queueTimeHours', 0)),
                'move': float(data.get('moveTimeHours', 0)),
                'sourcing': data.get('sourcingType', 'Make'),
                'active': '1' if data.get('isActive') else '0'
            })
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/routings/<string:routing_id>', methods=['DELETE'])
def delete_routing(routing_id):
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text("DELETE FROM t_WorkCenterRouting WHERE rowid = :id"), {'id': routing_id})
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/routings/<string:routing_id>/instructions')
def get_routing_instructions(routing_id):
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT InstructionID, StepNumber, Description, DescriptionLocal,
                   SetupInstructions, SetupInstructionsLocal,
                   OperatingInstructions, OperatingInstructionsLocal,
                   QualityCheckpoints, QualityCheckpointsLocal,
                   SafetyNotes, SafetyNotesLocal,
                   ImagePath, VideoPath, DisplayOrder, IsActive
            FROM t_WorkInstructions
            WHERE RoutingID = :id AND IsActive = '1'
            ORDER BY StepNumber, DisplayOrder
        """), {'id': routing_id}).fetchall()
        instructions = [{
            'instructionId': r[0],
            'stepNumber': r[1],
            'description': r[2],
            'descriptionLocal': r[3],
            'setupInstructions': r[4],
            'setupInstructionsLocal': r[5],
            'operatingInstructions': r[6],
            'operatingInstructionsLocal': r[7],
            'qualityCheckpoints': r[8],
            'qualityCheckpointsLocal': r[9],
            'safetyNotes': r[10],
            'safetyNotesLocal': r[11],
            'imagePath': r[12],
            'videoPath': r[13],
            'displayOrder': r[14],
            'isActive': str(r[15]) == '1' if r[15] is not None else False
        } for r in rows]
    return jsonify(instructions)


@api_bp.route('/routings/<string:routing_id>/instructions', methods=['POST'])
def add_routing_instruction(routing_id):
    data = request.json
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    try:
        with engine.connect() as conn:
            new_id = _new_id()
            today_key = str(get_today_key())
            conn.execute(text("""
                INSERT INTO t_WorkInstructions (
                    InstructionID, RoutingID, StepNumber, Description, DescriptionLocal,
                    SetupInstructions, SetupInstructionsLocal,
                    OperatingInstructions, OperatingInstructionsLocal,
                    QualityCheckpoints, QualityCheckpointsLocal,
                    SafetyNotes, SafetyNotesLocal,
                    ImagePath, VideoPath, DisplayOrder, IsActive,
                    DemoIndustryCode, CreatedDateKey, ModifiedDateKey
                ) VALUES (
                    :iid, :routing, :step, :desc, :desc_local,
                    :setup, :setup_local,
                    :operating, :operating_local,
                    :quality, :quality_local,
                    :safety, :safety_local,
                    :image, :video, :order, '1',
                    :industry, :datekey, :datekey
                )
            """), {
                'iid': new_id,
                'routing': routing_id,
                'step': str(data.get('stepNumber', 1)),
                'desc': data.get('description', ''),
                'desc_local': data.get('descriptionLocal', ''),
                'setup': data.get('setupInstructions', ''),
                'setup_local': data.get('setupInstructionsLocal', ''),
                'operating': data.get('operatingInstructions', ''),
                'operating_local': data.get('operatingInstructionsLocal', ''),
                'quality': data.get('qualityCheckpoints', ''),
                'quality_local': data.get('qualityCheckpointsLocal', ''),
                'safety': data.get('safetyNotes', ''),
                'safety_local': data.get('safetyNotesLocal', ''),
                'image': data.get('imagePath', ''),
                'video': data.get('videoPath', ''),
                'order': str(data.get('displayOrder', 0)),
                'industry': industry,
                'datekey': today_key
            })
            conn.commit()
        return jsonify({'success': True, 'instructionId': new_id})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/routings/instructions/<string:instruction_id>', methods=['PUT'])
def update_routing_instruction(instruction_id):
    data = request.json
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text("""
                UPDATE t_WorkInstructions SET
                    StepNumber = :step,
                    Description = :desc,
                    DescriptionLocal = :desc_local,
                    SetupInstructions = :setup,
                    SetupInstructionsLocal = :setup_local,
                    OperatingInstructions = :operating,
                    OperatingInstructionsLocal = :operating_local,
                    QualityCheckpoints = :quality,
                    QualityCheckpointsLocal = :quality_local,
                    SafetyNotes = :safety,
                    SafetyNotesLocal = :safety_local,
                    ImagePath = :image,
                    VideoPath = :video,
                    DisplayOrder = :order,
                    ModifiedDateKey = :datekey
                WHERE InstructionID = :id
            """), {
                'id': instruction_id,
                'step': str(data.get('stepNumber', 1)),
                'desc': data.get('description', ''),
                'desc_local': data.get('descriptionLocal', ''),
                'setup': data.get('setupInstructions', ''),
                'setup_local': data.get('setupInstructionsLocal', ''),
                'operating': data.get('operatingInstructions', ''),
                'operating_local': data.get('operatingInstructionsLocal', ''),
                'quality': data.get('qualityCheckpoints', ''),
                'quality_local': data.get('qualityCheckpointsLocal', ''),
                'safety': data.get('safetyNotes', ''),
                'safety_local': data.get('safetyNotesLocal', ''),
                'image': data.get('imagePath', ''),
                'video': data.get('videoPath', ''),
                'order': str(data.get('displayOrder', 0)),
                'datekey': str(get_today_key())
            })
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/routings/instructions/<string:instruction_id>', methods=['DELETE'])
def delete_routing_instruction(instruction_id):
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text("DELETE FROM t_WorkInstructions WHERE InstructionID = :id"), {'id': instruction_id})
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


# ==================== ROUTINGS — CSV I/O ====================

@api_bp.route('/routings/import', methods=['POST'])
def import_routings_csv():
    file = request.files.get('file')
    if not file:
        return jsonify({'success': False, 'error': 'No file uploaded'}), 400

    tenant_id = session.get('tenant_id', 1)
    if tenant_id == 0:
        return jsonify({
            'success': False,
            'error': 'Super Admin cannot import data. Switch to a specific tenant first.'
        }), 400

    try:
        reader, encoding, delimiter = read_csv_upload(file)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400

    rows_cache = []
    product_ids = set()
    work_center_ids = set()
    for line_no, row in enumerate(reader, start=2):
        pid = (row.get('ProductID') or '').strip()
        wc = (row.get('WorkCenterID') or '').strip()
        rows_cache.append((line_no, row))
        if pid:
            product_ids.add(pid)
        if wc:
            work_center_ids.add(wc)

    engine = get_engine()
    valid_products = set()
    valid_work_centers = set()

    with engine.connect() as conn:
        if product_ids:
            placeholders = ','.join(f':p{i}' for i in range(len(product_ids)))
            params = {f'p{i}': value for i, value in enumerate(product_ids)}
            params['t'] = tenant_id
            rows = conn.execute(
                text(
                    f"SELECT ProductId FROM t_Product "
                    f"WHERE TenantID = :t AND ProductId IN ({placeholders})"
                ),
                params
            ).fetchall()
            valid_products = {row[0] for row in rows}

        if work_center_ids:
            placeholders = ','.join(f':w{i}' for i in range(len(work_center_ids)))
            params = {f'w{i}': value for i, value in enumerate(work_center_ids)}
            params['t'] = tenant_id
            rows = conn.execute(
                text(
                    f"SELECT WorkCenterID FROM t_WorkCenter "
                    f"WHERE TenantID = :t AND WorkCenterID IN ({placeholders})"
                ),
                params
            ).fetchall()
            valid_work_centers = {row[0] for row in rows}

        inserted = updated = skipped = 0
        errors = []

        def _decimal(value, default=0):
            if value is None:
                return default
            value = str(value).strip()
            if value == '':
                return default
            try:
                return float(value)
            except (ValueError, TypeError):
                return default

        def _flag(value, default='0'):
            if value is None:
                return default
            value = str(value).strip().lower()
            if value in ('1', 'true', 'yes', 'y'):
                return '1'
            if value in ('0', 'false', 'no', 'n', ''):
                return '0'
            return default

        for line_no, row in rows_cache:
            try:
                pid = (row.get('ProductID') or '').strip()
                wc = (row.get('WorkCenterID') or '').strip()
                seq_raw = (row.get('OperationSequence') or '').strip()
                if not pid or not wc or seq_raw == '':
                    skipped += 1
                    continue

                if pid not in valid_products:
                    errors.append(f'Line {line_no}: Product {pid!r} not found in your tenant')
                    skipped += 1
                    continue
                if wc not in valid_work_centers:
                    errors.append(f'Line {line_no}: Work center {wc!r} not found in your tenant')
                    skipped += 1
                    continue

                try:
                    seq = int(float(seq_raw))
                except (ValueError, TypeError):
                    errors.append(f'Line {line_no}: OperationSequence {seq_raw!r} is not a number')
                    skipped += 1
                    continue

                data = {
                    'SetupTimeHours': _decimal(row.get('SetupTimeHours')),
                    'RunTimeHoursPerUnit': _decimal(row.get('RunTimeHoursPerUnit')),
                    'QueueTimeHours': _decimal(row.get('QueueTimeHours')),
                    'MoveTimeHours': _decimal(row.get('MoveTimeHours')),
                    'SourcingType': (row.get('SourcingType') or 'Make').strip() or 'Make',
                    'IsActive': _flag(row.get('IsActive'), '1'),
                }

                result = upsert_row(
                    conn,
                    't_WorkCenterRouting',
                    {'ProductID': pid, 'WorkCenterID': wc, 'OperationSequence': seq},
                    data,
                    tenant_id=None,
                )
                if result == 'inserted':
                    inserted += 1
                else:
                    updated += 1
            except Exception as e:
                errors.append(f'Line {line_no}: {str(e)}')

        conn.commit()

    return jsonify({
        'success': True,
        'inserted': inserted,
        'updated': updated,
        'skipped': skipped,
        'errors': errors,
        'encoding': encoding,
        'delimiter': delimiter,
    })


@api_bp.route('/routings/export')
def export_routings():
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT r.ProductID, p.descEnglish, r.WorkCenterID, r.OperationSequence,
                   r.SetupTimeHours, r.RunTimeHoursPerUnit, r.QueueTimeHours, r.MoveTimeHours,
                   r.SourcingType, r.IsActive
            FROM t_WorkCenterRouting r
            JOIN t_Product p ON r.ProductID = p.ProductId
            WHERE (p.TenantID = :tenant_id OR :tenant_id = 0)
            ORDER BY p.descEnglish, r.OperationSequence
        """), {'tenant_id': tenant_id}).fetchall()
    return write_csv_response(
        rows,
        ['ProductID', 'ProductName', 'WorkCenterID', 'OperationSequence',
         'SetupTimeHours', 'RunTimeHoursPerUnit', 'QueueTimeHours', 'MoveTimeHours',
         'SourcingType', 'IsActive'],
        'routings.csv',
    )


# ==================== BOM FOR JOIN MAP ====================

@api_bp.route('/bom')
def get_bom_for_product():
    product_id = request.args.get('product_id')
    if not product_id:
        return jsonify([])

    engine = get_engine()
    today_key = str(get_today_key())
    try:
        with engine.connect() as conn:
            rows = conn.execute(text('''
                SELECT b.ComponentProductID, p.descEnglish as ComponentName, 
                       b.Quantity, b.OperationSequence
                FROM t_BOM b
                JOIN t_Product p ON b.ComponentProductID = p.ProductId
                WHERE b.ParentProductID = :pid
                  AND (b.ObsoleteDateKey IS NULL OR b.ObsoleteDateKey >= :today)
                ORDER BY b.OperationSequence
            '''), {'pid': product_id, 'today': today_key}).fetchall()

            return jsonify([{
                'componentProductId': r[0],
                'componentName': r[1],
                'quantity': r[2],
                'operationSequence': r[3] or 0
            } for r in rows])
    except Exception as e:
        print(f"BOM API error: {e}")
        return jsonify([])


# ==================== ENGINEERING CHANGE ORDER (ECO) ====================

def generate_eco_number():
    year = datetime.now().year
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        if tenant_id == 0:
            count = conn.execute(text("""
                SELECT COUNT(*) FROM t_ECO WHERE ECONumber LIKE :pattern
            """), {'pattern': f'ECO-{year}-%'}).scalar() or 0
        else:
            count = conn.execute(text("""
                SELECT COUNT(*) FROM t_ECO
                WHERE ECONumber LIKE :pattern
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """), {'pattern': f'ECO-{year}-%', 'tenant_id': tenant_id}).scalar() or 0
    return f"ECO-{year}-{str(count + 1).zfill(3)}"


@api_bp.route('/eco')
def get_eco_list():
    tenant_id = session.get('tenant_id', 1)
    status = request.args.get('status')
    priority = request.args.get('priority')
    product_id = request.args.get('product_id')

    engine = get_engine()
    query = """
        SELECT ECOID, ECONumber, Title, Description, AffectedProductID,
               Reason, Priority, Status, RequestedBy, RequestedDateKey,
               ApprovedBy, ApprovedDateKey, ImplementedBy, ImplementedDateKey,
               ImpactAnalysis, RiskAssessment, ProjectID
        FROM t_ECO
        WHERE (TenantID = :tenant_id OR :tenant_id = 0)
    """
    params = {'tenant_id': tenant_id}

    if status:
        query += " AND Status = :status"
        params['status'] = status
    if priority:
        query += " AND Priority = :priority"
        params['priority'] = priority
    if product_id:
        query += " AND AffectedProductID = :product"
        params['product'] = product_id

    query += " ORDER BY RequestedDateKey DESC, ECOID DESC"

    with engine.connect() as conn:
        rows = conn.execute(text(query), params).fetchall()
        eco_list = [{
            'ecoId': r[0],
            'ecoNumber': r[1],
            'title': r[2],
            'description': r[3],
            'affectedProductId': r[4],
            'reason': r[5],
            'priority': r[6],
            'status': r[7],
            'requestedBy': r[8],
            'requestedDateKey': r[9],
            'approvedBy': r[10],
            'approvedDateKey': r[11],
            'implementedBy': r[12],
            'implementedDateKey': r[13],
            'impactAnalysis': r[14],
            'riskAssessment': r[15],
            'projectId': r[16]
        } for r in rows]
    return jsonify(eco_list)


@api_bp.route('/eco/<string:eco_id>')
def get_eco_detail(eco_id):
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT ECOID, ECONumber, Title, TitleLocal, Description, DescriptionLocal,
                   AffectedProductID, Reason, Priority, Status, RequestedBy, RequestedDateKey,
                   ApprovedBy, ApprovedDateKey, ImplementedBy, ImplementedDateKey,
                   ImpactAnalysis, RiskAssessment, ProjectID
            FROM t_ECO
            WHERE ECOID = :id
              AND (TenantID = :tenant_id OR :tenant_id = 0)
        """), {'id': eco_id, 'tenant_id': tenant_id}).fetchone()
        if not row:
            return jsonify({'error': 'ECO not found'}), 404
        return jsonify({
            'ecoId': row[0],
            'ecoNumber': row[1],
            'title': row[2],
            'titleLocal': row[3],
            'description': row[4],
            'descriptionLocal': row[5],
            'affectedProductId': row[6],
            'reason': row[7],
            'priority': row[8],
            'status': row[9],
            'requestedBy': row[10],
            'requestedDateKey': row[11],
            'approvedBy': row[12],
            'approvedDateKey': row[13],
            'implementedBy': row[14],
            'implementedDateKey': row[15],
            'impactAnalysis': row[16],
            'riskAssessment': row[17],
            'projectId': row[18]
        })


@api_bp.route('/eco/stats')
def eco_stats():
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT
                COUNT(*)                                              AS total,
                SUM(CASE WHEN Status = 'Draft'       THEN 1 ELSE 0 END) AS draft,
                SUM(CASE WHEN Status = 'Review'      THEN 1 ELSE 0 END) AS review,
                SUM(CASE WHEN Status = 'Approved'    THEN 1 ELSE 0 END) AS approved,
                SUM(CASE WHEN Status = 'Implemented' THEN 1 ELSE 0 END) AS implemented,
                SUM(CASE WHEN Status = 'Rejected'    THEN 1 ELSE 0 END) AS rejected
            FROM t_ECO
            WHERE (TenantID = :tenant_id OR :tenant_id = 0)
        """), {'tenant_id': tenant_id}).fetchone()
    return jsonify({
        'total': row[0] or 0,
        'draft': row[1] or 0,
        'review': row[2] or 0,
        'approved': row[3] or 0,
        'implemented': row[4] or 0,
        'rejected': row[5] or 0
    })


@api_bp.route('/eco', methods=['POST'])
def create_eco():
    data = request.json
    industry = session.get('demo_industry', 'valve')
    user_id = session.get('user_id', 1)
    today_key = str(get_today_key())

    eco_number = generate_eco_number()

    engine = get_engine()
    try:
        with engine.connect() as conn:
            new_id = _new_id()
            conn.execute(text("""
                INSERT INTO t_ECO (
                    ECOID, ECONumber, Title, TitleLocal, Description, DescriptionLocal,
                    AffectedProductID, Reason, Priority, Status,
                    RequestedBy, RequestedDateKey, DemoIndustryCode, ProjectID
                ) VALUES (
                    :eid, :number, :title, :title_local, :desc, :desc_local,
                    :product, :reason, :priority, 'Draft',
                    :requested_by, :datekey, :industry, :project
                )
            """), {
                'eid': new_id,
                'number': eco_number,
                'title': data['title'],
                'title_local': data.get('titleLocal', ''),
                'desc': data.get('description', ''),
                'desc_local': data.get('descriptionLocal', ''),
                'product': data['affectedProductId'],
                'reason': data.get('reason', ''),
                'priority': data.get('priority', 'Medium'),
                'requested_by': user_id,
                'datekey': today_key,
                'industry': industry,
                'project': data.get('projectId', '')
            })
            conn.commit()
        return jsonify({'success': True, 'ecoNumber': eco_number, 'ecoId': new_id})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/eco/<string:eco_id>', methods=['PUT'])
def update_eco(eco_id):
    data = request.json
    engine = get_engine()
    try:
        with engine.connect() as conn:
            status_row = conn.execute(text("SELECT Status FROM t_ECO WHERE ECOID = :id"), {'id': eco_id}).fetchone()
            if not status_row:
                return jsonify({'error': 'ECO not found'}), 404
            if status_row[0] != 'Draft':
                return jsonify({'error': 'ECO cannot be edited in current status'}), 400

            conn.execute(text("""
                UPDATE t_ECO SET
                    Title = :title,
                    TitleLocal = :title_local,
                    Description = :desc,
                    DescriptionLocal = :desc_local,
                    AffectedProductID = :product,
                    Reason = :reason,
                    Priority = :priority,
                    ProjectID = :project
                WHERE ECOID = :id
            """), {
                'id': eco_id,
                'title': data['title'],
                'title_local': data.get('titleLocal', ''),
                'desc': data.get('description', ''),
                'desc_local': data.get('descriptionLocal', ''),
                'product': data['affectedProductId'],
                'reason': data.get('reason', ''),
                'priority': data.get('priority', 'Medium'),
                'project': data.get('projectId', '')
            })
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/eco/<string:eco_id>/submit', methods=['POST'])
def submit_eco(eco_id):
    engine = get_engine()
    with engine.connect() as conn:
        status_row = conn.execute(text("SELECT Status FROM t_ECO WHERE ECOID = :id"), {'id': eco_id}).fetchone()
        if not status_row:
            return jsonify({'error': 'ECO not found'}), 404
        if status_row[0] != 'Draft':
            return jsonify({'error': 'ECO cannot be submitted'}), 400

        conn.execute(text("UPDATE t_ECO SET Status = 'Review' WHERE ECOID = :id"), {'id': eco_id})
        conn.commit()
    return jsonify({'success': True, 'message': 'ECO submitted for review'})


@api_bp.route('/eco/<string:eco_id>/approve', methods=['POST'])
def approve_eco(eco_id):
    user_id = session.get('user_id', 1)
    today_key = str(get_today_key())
    engine = get_engine()
    with engine.connect() as conn:
        status_row = conn.execute(text("SELECT Status FROM t_ECO WHERE ECOID = :id"), {'id': eco_id}).fetchone()
        if not status_row:
            return jsonify({'error': 'ECO not found'}), 404
        if status_row[0] != 'Review':
            return jsonify({'error': 'ECO must be in Review status to approve'}), 400

        conn.execute(text("""
            UPDATE t_ECO SET 
                Status = 'Approved',
                ApprovedBy = :user,
                ApprovedDateKey = :datekey
            WHERE ECOID = :id
        """), {'id': eco_id, 'user': user_id, 'datekey': today_key})
        conn.commit()
    return jsonify({'success': True, 'message': 'ECO approved'})


@api_bp.route('/eco/<string:eco_id>/reject', methods=['POST'])
def reject_eco(eco_id):
    engine = get_engine()
    with engine.connect() as conn:
        status_row = conn.execute(text("SELECT Status FROM t_ECO WHERE ECOID = :id"), {'id': eco_id}).fetchone()
        if not status_row:
            return jsonify({'error': 'ECO not found'}), 404
        if status_row[0] != 'Review':
            return jsonify({'error': 'ECO must be in Review status to reject'}), 400

        conn.execute(text("UPDATE t_ECO SET Status = 'Rejected' WHERE ECOID = :id"), {'id': eco_id})
        conn.commit()
    return jsonify({'success': True, 'message': 'ECO rejected'})


@api_bp.route('/eco/<string:eco_id>/implement', methods=['POST'])
def implement_eco(eco_id):
    user_id = session.get('user_id', 1)
    today_key = str(get_today_key())
    engine = get_engine()
    with engine.connect() as conn:
        status_row = conn.execute(text("SELECT Status FROM t_ECO WHERE ECOID = :id"), {'id': eco_id}).fetchone()
        if not status_row:
            return jsonify({'error': 'ECO not found'}), 404
        if status_row[0] != 'Approved':
            return jsonify({'error': 'ECO must be Approved status to implement'}), 400

        conn.execute(text("""
            UPDATE t_ECO SET 
                Status = 'Implemented',
                ImplementedBy = :user,
                ImplementedDateKey = :datekey
            WHERE ECOID = :id
        """), {'id': eco_id, 'user': user_id, 'datekey': today_key})
        conn.commit()
    return jsonify({'success': True, 'message': 'ECO implemented'})


@api_bp.route('/eco/<string:eco_id>/cancel', methods=['POST'])
def cancel_eco(eco_id):
    engine = get_engine()
    with engine.connect() as conn:
        status_row = conn.execute(text("SELECT Status FROM t_ECO WHERE ECOID = :id"), {'id': eco_id}).fetchone()
        if not status_row:
            return jsonify({'error': 'ECO not found'}), 404
        if status_row[0] in ('Implemented', 'Rejected'):
            return jsonify({'error': 'ECO cannot be cancelled'}), 400

        conn.execute(text("UPDATE t_ECO SET Status = 'Cancelled' WHERE ECOID = :id"), {'id': eco_id})
        conn.commit()
    return jsonify({'success': True, 'message': 'ECO cancelled'})


@api_bp.route('/eco/<string:eco_id>/delete', methods=['DELETE'])
def delete_eco(eco_id):
    engine = get_engine()
    with engine.connect() as conn:
        status_row = conn.execute(text("SELECT Status FROM t_ECO WHERE ECOID = :id"), {'id': eco_id}).fetchone()
        if not status_row:
            return jsonify({'error': 'ECO not found'}), 404
        if status_row[0] not in ('Draft', 'Rejected', 'Cancelled'):
            return jsonify({'error': 'ECO cannot be deleted'}), 400

        conn.execute(text("DELETE FROM t_ECO WHERE ECOID = :id"), {'id': eco_id})
        conn.commit()
    return jsonify({'success': True})


# ==================== BOM ENDPOINTS ====================

@api_bp.route('/tree/<string:product_id>')
def bom_tree(product_id):
    industry, project_id = get_industry_and_project(request)
    effectivity_date = request.args.get('effectivity_date')
    engine = get_engine()
    today_key = str(int(datetime.now().strftime('%Y%m%d')))
    lang = session.get('lang', 'en')

    with engine.connect() as conn:
        if project_id and project_id not in ('All', ''):
            project_list = [x.strip() for x in project_id.split(',') if x.strip()]
            placeholders = ','.join([f':p{i}' for i in range(len(project_list))])
            params = {'pid': product_id, 'industry': industry}
            for i, pid in enumerate(project_list):
                params[f'p{i}'] = pid

            root_ok = conn.execute(text(f"""
                SELECT COUNT(*) FROM t_Product p
                WHERE p.ProductId = :pid
                  AND (p.DemoIndustryCode = :industry OR p.DemoIndustryCode IS NULL)
                  AND p.ProductId IN (
                      SELECT ProductID FROM t_ProjectProducts WHERE ProjectID IN ({placeholders})
                  )
            """), params).fetchone()[0]

            if not root_ok:
                return jsonify([])

        def build_tree(conn, parent_id):
            rows = conn.execute(text("""
                SELECT b.ComponentProductID, p.descEnglish, p.descFarsi, b.Quantity, b.ScrapFactor,
                       b.EffectivityDateKey, b.ObsoleteDateKey, b.BOMId
                FROM t_BOM b
                JOIN t_Product p ON b.ComponentProductID = p.ProductId
                WHERE b.ParentProductID = :parent
                  AND (b.ObsoleteDateKey IS NULL OR b.ObsoleteDateKey >= :today)
                  AND (p.DemoIndustryCode = :industry OR p.DemoIndustryCode IS NULL)
            """), {'parent': parent_id, 'today': today_key, 'industry': industry}).fetchall()

            children = []
            for row in rows:
                if effectivity_date and row[5] and str(row[5]) > effectivity_date:
                    continue

                display_name = row[1]
                if lang == 'fa' and row[2] and str(row[2]).strip() != '':
                    display_name = row[2]

                children.append({
                    'id': row[7],
                    'component_id': row[0],
                    'name': display_name,
                    'quantity': float(row[3]) if row[3] else 0,
                    'scrap_factor': row[4],
                    'effectivity': row[5],
                    'obsolete': row[6],
                    'locked': False,
                    'children': build_tree(conn, row[0])
                })
            return children

        tree = build_tree(conn, product_id)

    return jsonify(tree)


@api_bp.route('/component', methods=['POST'])
def add_component():
    data = request.json
    engine = get_engine()
    with engine.connect() as conn:
        new_id = _new_id()
        conn.execute(text('''
            INSERT INTO t_BOM (BOMId, ParentProductID, ComponentProductID, Quantity, ScrapFactor, EffectivityDateKey, ObsoleteDateKey)
            VALUES (:bid, :parent, :component, :qty, :scrap, :eff, :obs)
        '''), {
            'bid': new_id,
            'parent': data['parent_id'],
            'component': data['component_id'],
            'qty': data['quantity'],
            'scrap': str(data.get('scrap_factor', 0)),
            'eff': str(data.get('effectivity_date')) if data.get('effectivity_date') else None,
            'obs': str(data.get('obsolete_date')) if data.get('obsolete_date') else None
        })
        conn.commit()
    return jsonify({'success': True, 'bomId': new_id, 'message': 'Component added'})


@api_bp.route('/component/<string:bom_id>', methods=['PUT'])
def update_component(bom_id):
    data = request.json
    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(text('''
            UPDATE t_BOM SET Quantity=:qty, ScrapFactor=:scrap, EffectivityDateKey=:eff, ObsoleteDateKey=:obs
            WHERE BOMId = :id
        '''), {
            'qty': data['quantity'],
            'scrap': str(data.get('scrap_factor', 0)),
            'eff': str(data.get('effectivity_date')) if data.get('effectivity_date') else None,
            'obs': str(data.get('obsolete_date')) if data.get('obsolete_date') else None,
            'id': bom_id
        })
        conn.commit()
    return jsonify({'success': True})


@api_bp.route('/component/<string:bom_id>', methods=['DELETE'])
def delete_component(bom_id):
    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(text('DELETE FROM t_BOM WHERE BOMId = :id'), {'id': bom_id})
        conn.commit()
    return jsonify({'success': True})


@api_bp.route('/where-used/<string:component_id>')
def where_used(component_id):
    industry, _project_id = get_industry_and_project(request)
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text('''
            SELECT p.ProductId, p.descEnglish, b.Quantity
            FROM t_BOM b
            JOIN t_Product p ON b.ParentProductID = p.ProductId
            WHERE b.ComponentProductID = :comp
              AND (p.DemoIndustryCode = :industry OR p.DemoIndustryCode IS NULL)
        '''), {'comp': component_id, 'industry': industry}).fetchall()
    return jsonify([{'ProductID': r[0], 'ProductName': r[1], 'Quantity': r[2]} for r in rows])


@api_bp.route('/import', methods=['POST'])
def import_bom_csv():
    file = request.files.get('file')
    if not file:
        return jsonify({'success': False, 'error': 'No file uploaded'}), 400

    tenant_id = session.get('tenant_id', 1)
    if tenant_id == 0:
        return jsonify({
            'success': False,
            'error': 'Super Admin cannot import data. Switch to a specific tenant first.'
        }), 400

    try:
        reader, encoding, delimiter = read_csv_upload(file)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400

    rows_cache = []
    referenced_ids = set()
    for line_no, row in enumerate(reader, start=2):
        parent = (row.get('ParentProductID') or '').strip()
        component = (row.get('ComponentProductID') or '').strip()
        rows_cache.append((line_no, row))
        if parent:
            referenced_ids.add(parent)
        if component:
            referenced_ids.add(component)

    engine = get_engine()
    valid_ids = set()
    with engine.connect() as conn:
        if referenced_ids:
            placeholders = ','.join(f':p{i}' for i in range(len(referenced_ids)))
            params = {f'p{i}': value for i, value in enumerate(referenced_ids)}
            params['t'] = tenant_id
            rows = conn.execute(
                text(
                    f"SELECT ProductId FROM t_Product "
                    f"WHERE TenantID = :t AND ProductId IN ({placeholders})"
                ),
                params
            ).fetchall()
            valid_ids = {row[0] for row in rows}

        inserted = updated = skipped = 0
        errors = []

        def _decimal(value, default=0):
            if value is None:
                return default
            value = str(value).strip()
            if value == '':
                return default
            try:
                return float(value)
            except (ValueError, TypeError):
                return default

        for line_no, row in rows_cache:
            try:
                parent = (row.get('ParentProductID') or '').strip()
                component = (row.get('ComponentProductID') or '').strip()
                if not parent or not component:
                    skipped += 1
                    continue
                if parent not in valid_ids:
                    errors.append(f'Line {line_no}: parent product {parent!r} not found in your tenant')
                    skipped += 1
                    continue
                if component not in valid_ids:
                    errors.append(f'Line {line_no}: component product {component!r} not found in your tenant')
                    skipped += 1
                    continue

                data = {
                    'Quantity': _decimal(row.get('Quantity'), 1),
                    'ScrapFactor': (row.get('ScrapFactor') or '0').strip() or '0',
                    'EffectivityDateKey': (row.get('EffectivityDateKey') or '').strip() or None,
                    'ObsoleteDateKey': (row.get('ObsoleteDateKey') or '').strip() or None,
                    'OperationSequence': (row.get('OperationSequence') or '').strip() or None,
                    'IsActive': (row.get('IsActive') or '1').strip() or '1',
                }

                result = upsert_row(
                    conn,
                    't_BOM',
                    {'ParentProductID': parent, 'ComponentProductID': component, 'TenantID': tenant_id},
                    data,
                    tenant_id=tenant_id,
                )
                if result == 'inserted':
                    inserted += 1
                else:
                    updated += 1
            except Exception as e:
                errors.append(f'Line {line_no}: {str(e)}')

        conn.commit()

    return jsonify({
        'success': True,
        'inserted': inserted,
        'updated': updated,
        'skipped': skipped,
        'errors': errors,
        'encoding': encoding,
        'delimiter': delimiter,
    })


@api_bp.route('/export/<string:product_id>')
def export_bom_csv(product_id):
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT ParentProductID, ComponentProductID, Quantity, ScrapFactor,
                   EffectivityDateKey, ObsoleteDateKey, OperationSequence, IsActive
            FROM t_BOM
            WHERE ParentProductID = :prod
              AND (TenantID = :tenant_id OR :tenant_id = 0)
            ORDER BY OperationSequence, ComponentProductID
        """), {'prod': product_id, 'tenant_id': tenant_id}).fetchall()
    return write_csv_response(
        rows,
        ['ParentProductID', 'ComponentProductID', 'Quantity', 'ScrapFactor',
         'EffectivityDateKey', 'ObsoleteDateKey', 'OperationSequence', 'IsActive'],
        f'bom_{product_id}.csv',
    )


@api_bp.route('/stats')
def bom_stats():
    industry, project_id = get_industry_and_project(request)
    engine = get_engine()
    today_key = str(int(datetime.now().strftime('%Y%m%d')))

    project_filter = ""
    params = {'today': today_key, 'industry': industry}
    if project_id and project_id not in ('All', ''):
        project_list = [x.strip() for x in project_id.split(',') if x.strip()]
        placeholders = ','.join([f':p{i}' for i in range(len(project_list))])
        project_filter = f"""
            AND b.ParentProductID IN (
                SELECT ProductID FROM t_ProjectProducts WHERE ProjectID IN ({placeholders})
            )
        """
        for i, pid in enumerate(project_list):
            params[f'p{i}'] = pid

    with engine.connect() as conn:
        total = conn.execute(text(f"""
            SELECT COUNT(*) FROM t_BOM b
            JOIN t_Product p ON b.ComponentProductID = p.ProductId
            WHERE (b.ObsoleteDateKey IS NULL OR b.ObsoleteDateKey >= :today)
              AND (p.DemoIndustryCode = :industry OR p.DemoIndustryCode IS NULL)
              {project_filter}
        """), params).fetchone()[0]

        where_used = conn.execute(text(f"""
            SELECT COUNT(DISTINCT b.ParentProductID) FROM t_BOM b
            JOIN t_Product p ON b.ComponentProductID = p.ProductId
            WHERE (p.DemoIndustryCode = :industry OR p.DemoIndustryCode IS NULL)
              {project_filter}
        """), params).fetchone()[0]

        pending_ecos = conn.execute(
            text("SELECT COUNT(*) FROM t_ECO WHERE Status IN ('Draft', 'Review') "
                 "AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)"),
            {'industry': industry}
        ).fetchone()[0]

        locked_docs = conn.execute(text("""
            SELECT COUNT(*) FROM t_EngineeringDocument
            WHERE CheckedOutBy IS NOT NULL
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        """), {'industry': industry}).fetchone()[0]

    return jsonify({
        'totalComponents': total,
        'whereUsedRefs': where_used,
        'pendingECOs': pending_ecos,
        'lockedDocuments': locked_docs
    })


@api_bp.route('/component/<string:component_id>/summary')
def component_summary(component_id):
    industry, _project_id = get_industry_and_project(request)
    engine = get_engine()
    summary = {
        'component_id': component_id,
        'name': '',
        'inventory': {'on_hand': 0, 'reserved': 0, 'available': 0, 'low_stock_threshold': 0},
        'quality': {'assigned_operations_count': 0, 'last_inspection_result': 'N/A', 'last_inspection_date': None},
        'purchasing': {'open_pos_count': 0, 'overdue_pos_count': 0, 'preferred_supplier': '', 'standard_lead_time_days': 0},
        'production': {'active_orders_using_count': 0, 'required_next_30_days': 0},
        'non_conformance': {'open_ncrs_count': 0, 'closed_ncrs_count': 0},
        'engineering': {'pending_ecos_count': 0, 'document_count': 0},
        'sales': {'sold_as_spare_ytd': 0, 'service_orders_count': 0}
    }

    with engine.connect() as conn:
        row = conn.execute(text('''
            SELECT descEnglish, TRY_CAST(SafetyStock AS DECIMAL(18,4)) FROM t_Product 
            WHERE ProductId = :pid AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'pid': component_id, 'industry': industry}).fetchone()
        if row:
            summary['name'] = row[0] or ''
            summary['inventory']['low_stock_threshold'] = float(row[1]) if row[1] is not None else 0

        inv = conn.execute(text('''
            SELECT SUM(Qty) FROM t_InventoryOnHand 
            WHERE ProductID = :pid AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'pid': component_id, 'industry': industry}).fetchone()
        on_hand = float(inv[0]) if inv and inv[0] is not None else 0
        summary['inventory']['on_hand'] = on_hand
        summary['inventory']['available'] = on_hand

        qual_count = conn.execute(text('''
            SELECT COUNT(*) FROM t_QualityOperationAssignment
            WHERE SourceType = 'Product' AND SourceID = :pid 
              AND IsActive = '1'
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'pid': component_id, 'industry': industry}).fetchone()[0]
        summary['quality']['assigned_operations_count'] = qual_count

        last_batch = conn.execute(text('''
            SELECT TOP 1 OverallResult, InspectionDateKey
            FROM t_QualityInspectionBatch
            WHERE ProductID = :product_id AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
              AND OverallResult IS NOT NULL
            ORDER BY InspectionDateKey DESC
        '''), {'product_id': component_id, 'industry': industry}).fetchone()
        if last_batch:
            summary['quality']['last_inspection_result'] = last_batch[0]
            if last_batch[1]:
                dk = int(last_batch[1])
                summary['quality']['last_inspection_date'] = f"{dk//10000}-{(dk%10000)//100:02d}-{dk%100:02d}"

        open_pos = conn.execute(text('''
            SELECT COUNT(DISTINCT po.PurchaseOrderID) FROM t_PurchaseOrder po
            JOIN t_PurchaseOrderDetail pod ON po.PurchaseOrderID = pod.PurchaseOrderID
            WHERE pod.ProductID = :pid AND po.Status NOT IN ('Completed', 'Cancelled')
              AND (po.DemoIndustryCode = :industry OR po.DemoIndustryCode IS NULL)
        '''), {'pid': component_id, 'industry': industry}).fetchone()[0]
        summary['purchasing']['open_pos_count'] = open_pos

        pref = conn.execute(text('''
            SELECT TOP 1 s.SupplierName, prod.LeadTime
            FROM t_PurchaseOrder po
            JOIN t_PurchaseOrderDetail pod ON po.PurchaseOrderID = pod.PurchaseOrderID
            JOIN t_Suppliers s ON po.SupplierID = s.SupplierID
            JOIN t_Product prod ON pod.ProductID = prod.ProductId
            WHERE pod.ProductID = :pid AND (po.DemoIndustryCode = :industry OR po.DemoIndustryCode IS NULL)
            GROUP BY s.SupplierName, prod.LeadTime, po.SupplierID
            ORDER BY COUNT(*) DESC
        '''), {'pid': component_id, 'industry': industry}).fetchone()
        if pref:
            summary['purchasing']['preferred_supplier'] = pref[0] or ''
            summary['purchasing']['standard_lead_time_days'] = pref[1] or 0
        else:
            lt = conn.execute(text('''
                SELECT LeadTime FROM t_Product 
                WHERE ProductId = :pid AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
            '''), {'pid': component_id, 'industry': industry}).fetchone()
            if lt:
                summary['purchasing']['standard_lead_time_days'] = lt[0] or 0

        active_orders = conn.execute(text('''
            SELECT COUNT(*) FROM t_ProductionOrder
            WHERE ProductId = :pid AND Status NOT IN ('Completed', 'Closed', 'Canceled')
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'pid': component_id, 'industry': industry}).fetchone()[0]
        summary['production']['active_orders_using_count'] = active_orders

        today_key_int = get_today_key()
        future_key = int((datetime.now() + timedelta(days=30)).strftime('%Y%m%d'))
        req_30 = conn.execute(text('''
            SELECT SUM(OrderQuantity) FROM t_ProductionOrder
            WHERE ProductId = :pid AND Status NOT IN ('Completed', 'Closed', 'Canceled')
              AND StartDateKey BETWEEN :today AND :future
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'pid': component_id, 'industry': industry, 'today': today_key_int, 'future': future_key}).fetchone()[0] or 0
        summary['production']['required_next_30_days'] = float(req_30)

        open_ncrs = conn.execute(text('''
            SELECT COUNT(*) FROM t_NonConformance 
            WHERE ProductID = :pid AND Status = 'Open'
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'pid': component_id, 'industry': industry}).fetchone()[0]
        closed_ncrs = conn.execute(text('''
            SELECT COUNT(*) FROM t_NonConformance 
            WHERE ProductID = :pid AND Status = 'Closed'
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'pid': component_id, 'industry': industry}).fetchone()[0]
        summary['non_conformance']['open_ncrs_count'] = open_ncrs
        summary['non_conformance']['closed_ncrs_count'] = closed_ncrs

        doc_count = conn.execute(text('''
            SELECT COUNT(*) FROM t_EngineeringDocument
            WHERE (ProjectID IN (SELECT ProjectID FROM t_ProjectProducts WHERE ProductID = :pid)
               OR DocumentNumber LIKE :pat)
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'pid': component_id, 'pat': f'%{component_id}%', 'industry': industry}).fetchone()[0]
        summary['engineering']['document_count'] = doc_count

        year_start = int(f"{datetime.now().year}0101")
        sold_ytd = conn.execute(text('''
            SELECT SUM(Qty) FROM t_SalesOrder
            WHERE ProductID = :pid AND TRY_CAST(OrderDateKey AS INT) >= :start
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'pid': component_id, 'industry': industry, 'start': year_start}).fetchone()[0] or 0
        summary['sales']['sold_as_spare_ytd'] = float(sold_ytd)

    return jsonify(summary)


# ==================== PRODUCT ENDPOINTS ====================

@api_bp.route('/products')
def get_products():
    industry, project_id = get_industry_and_project(request)
    procurement = request.args.get('procurement_type')

    engine = get_engine()
    query = """
        SELECT ProductId, descEnglish, descFarsi, UOM, StandardCost, ProcurementType,
               ISNULL(NULLIF(LTRIM(RTRIM(Currency)), ''), 'USD') AS Currency
        FROM t_Product
        WHERE (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
    """
    params = {'industry': industry}

    if procurement:
        query += " AND ProcurementType = :proc"
        params['proc'] = procurement
    if project_id and project_id != 'All' and project_id != '':
        project_list = [p.strip() for p in project_id.split(',') if p.strip()]
        if project_list:
            named_placeholders = ','.join([f':proj_{i}' for i in range(len(project_list))])
            query += f" AND ProductId IN (SELECT ProductID FROM t_ProjectProducts WHERE ProjectID IN ({named_placeholders}))"
            for i, proj in enumerate(project_list):
                params[f'proj_{i}'] = proj

    query += " ORDER BY ProductId"

    with engine.connect() as conn:
        rows = conn.execute(text(query), params).fetchall()
        products = [{
            'ProductId': r[0],
            'ProductName': r[1] or r[0],
            'ProductNameFarsi': r[2] or r[1] or r[0],
            'UOM': r[3],
            'StandardCost': float(r[4]) if r[4] else 0.0,
            'ProcurementType': r[5],
            'Currency': r[6] or 'USD',
            'WarrantyMonths': 0
        } for r in rows]
    return jsonify(products)


@api_bp.route('/products/<string:product_id>')
def get_product(product_id):
    industry, _project_id = get_industry_and_project(request)
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(text('''
            SELECT ProductId, descEnglish, UOM, StandardCost, ProcurementType,
                   LeadTime, MinOrderQty, SafetyStock, IsManufactured, BatchSize, TechnicalDrawing
            FROM t_Product
            WHERE ProductId = :pid AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'pid': product_id, 'industry': industry}).fetchone()
        if not row:
            return jsonify({'error': 'Product not found'}), 404
        product = {
            'ProductId': row[0],
            'descEnglish': row[1],
            'UOM': row[2],
            'StandardCost': float(row[3]) if row[3] else 0,
            'ProcurementType': row[4],
            'LeadTime': row[5],
            'MinOrderQty': row[6],
            'SafetyStock': row[7],
            'IsManufactured': str(row[8]) == '1' if row[8] is not None else False,
            'BatchSize': row[9],
            'TechnicalDrawing': row[10],
            'WarrantyMonths': 0
        }
    return jsonify(product)


@api_bp.route('/products/<string:product_id>/profile')
def get_product_profile(product_id):
    industry = session.get('demo_industry', 'valve')
    lang = session.get('lang', 'en')
    engine = get_engine()

    def _num(value):
        if value is None or value == '':
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _localized(en_value, fa_value, alt_fa=None):
        if lang == 'fa':
            return (fa_value or '').strip() or (alt_fa or '').strip() or en_value or ''
        return en_value or (fa_value or '').strip() or (alt_fa or '').strip() or ''

    def _rows(sql, params):
        try:
            return conn.execute(text(sql), params).fetchall()
        except Exception as exc:
            print(f"product profile query failed: {exc}")
            return []

    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT p.*,
                   c.CategoryCode AS CatCode, c.CategoryName AS CatName,
                   c.CategoryNameLocal AS CatNameLocal,
                   c.Description AS CatDescription,
                   c.DescriptionLocal AS CatDescriptionLocal
            FROM t_Product p
            LEFT JOIN t_ProductCategory c ON p.ProductCategoryCode = c.CategoryCode
            WHERE p.ProductId = :pid
              AND (p.DemoIndustryCode = :industry OR p.DemoIndustryCode IS NULL)
        """), {'pid': product_id, 'industry': industry}).fetchone()

        if not row:
            return jsonify({'error': 'Product not found'}), 404

        m = row._mapping
        params = {'pid': product_id, 'industry': industry}

        bom_rows = _rows("""
            SELECT b.ComponentProductID AS pid,
                   p.descEnglish AS name_en, p.descFarsi AS name_fa,
                   p.ProductNameLocal AS name_local, p.UOM AS uom,
                   b.Quantity AS qty, b.OperationSequence AS op_seq,
                   b.ScrapFactor AS scrap_factor, b.Status AS status
            FROM t_BOM b
            LEFT JOIN t_Product p ON b.ComponentProductID = p.ProductId
            WHERE b.ParentProductID = :pid
              AND (b.DemoIndustryCode = :industry OR b.DemoIndustryCode IS NULL)
            ORDER BY TRY_CAST(b.OperationSequence AS INT), b.ComponentProductID
        """, params)

        where_rows = _rows("""
            SELECT b.ParentProductID AS pid,
                   p.descEnglish AS name_en, p.descFarsi AS name_fa,
                   p.ProductNameLocal AS name_local,
                   b.Quantity AS qty, b.Status AS status
            FROM t_BOM b
            LEFT JOIN t_Product p ON b.ParentProductID = p.ProductId
            WHERE b.ComponentProductID = :pid
              AND (b.DemoIndustryCode = :industry OR b.DemoIndustryCode IS NULL)
            ORDER BY b.ParentProductID
        """, params)

        inventory_rows = _rows("""
            SELECT WarehouseID, Qty, UnitCost, Currency, Status, DateKey, BatchNumber
            FROM t_InventoryOnHand
            WHERE ProductID = :pid
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
            ORDER BY WarehouseID, DateKey
        """, params)

        supplier_rows = _rows("""
            SELECT sp.SupplierPriceID, sp.SupplierID,
                   s.SupplierName AS supplier_en,
                   s.SupplierNameLocal AS supplier_local,
                   sp.Currency, sp.UnitPrice, sp.MinQty, sp.LeadTimeDays,
                   sp.EffectiveDateKey, sp.ExpiryDateKey, sp.IsPreferred
            FROM t_SupplierPrice sp
            LEFT JOIN t_Suppliers s ON sp.SupplierID = s.SupplierID
            WHERE sp.ProductID = :pid
              AND (sp.DemoIndustryCode = :industry OR sp.DemoIndustryCode IS NULL)
            ORDER BY CASE WHEN sp.IsPreferred IN ('1', 'Yes', 'yes', 'True', 'true')
                          THEN 0 ELSE 1 END,
                     TRY_CAST(sp.UnitPrice AS DECIMAL(18,4))
        """, params)

        price_history_rows = _rows("""
            SELECT PriceID, Price, Currency, PriceType, EffectiveDateKey,
                   ExpiryDateKey, CreatedDateKey, Notes
            FROM t_ProductPriceHistory
            WHERE ProductID = :pid
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
            ORDER BY TRY_CAST(EffectiveDateKey AS INT) DESC
        """, params)

        project_rows = _rows("""
            SELECT pp.ProjectID, pr.ProjectName AS project_en,
                   pr.ProjectNameLocal AS project_local,
                   pp.RequiredQuantity, pp.Status, pp.DeliveryDateKey,
                   pp.InstallationSequence, pp.SiteLocation
            FROM t_ProjectProducts pp
            LEFT JOIN t_Project pr ON pp.ProjectID = pr.ProjectID
            WHERE pp.ProductID = :pid
              AND (pp.DemoIndustryCode = :industry OR pp.DemoIndustryCode IS NULL)
            ORDER BY pp.ProjectID
        """, params)

        bom = [{
            'product_id': r[0],
            'name': _localized(r[1], r[3], r[2]),
            'uom': r[4] or '',
            'quantity': _num(r[5]),
            'operation_sequence': r[6],
            'scrap_factor': _num(r[7]),
            'status': r[8] or '',
        } for r in bom_rows]

        where_used = [{
            'product_id': r[0],
            'name': _localized(r[1], r[3], r[2]),
            'quantity': _num(r[4]),
            'status': r[5] or '',
        } for r in where_rows]

        inventory = [{
            'warehouse_id': r[0] or '',
            'quantity': _num(r[1]),
            'unit_cost': _num(r[2]),
            'currency': r[3] or '',
            'status': r[4] or '',
            'date_key': r[5],
            'batch_number': r[6] or '',
        } for r in inventory_rows]

        supplier_prices = [{
            'supplier_price_id': r[0],
            'supplier_id': r[1] or '',
            'supplier_name': _localized(r[2], r[3]),
            'currency': r[4] or '',
            'unit_price': _num(r[5]),
            'min_qty': r[6],
            'lead_time_days': r[7],
            'effective_date_key': r[8],
            'expiry_date_key': r[9],
            'is_preferred': str(r[10] or '') in ('1', 'Yes', 'yes', 'True', 'true'),
        } for r in supplier_rows]

        price_history = [{
            'price_id': r[0],
            'price': _num(r[1]),
            'currency': r[2] or '',
            'price_type': r[3] or '',
            'effective_date_key': r[4],
            'expiry_date_key': r[5],
            'created_date_key': r[6],
            'notes': r[7] or '',
        } for r in price_history_rows]

        projects = [{
            'project_id': r[0],
            'name': _localized(r[1], r[2]),
            'required_quantity': _num(r[3]),
            'status': r[4] or '',
            'delivery_date_key': r[5],
            'installation_sequence': r[6],
            'site_location': r[7] or '',
        } for r in project_rows]

        on_hand_qty = sum(item['quantity'] or 0 for item in inventory)

        fx_cache = {}
        product_currency = normalize_currency(m['Currency'], 'USD')
        source_currency = normalize_currency(m['Currency'], None)
        standard_cost = _num(m['StandardCost'])
        standard_cost_irr = None
        if standard_cost is not None and source_currency:
            rate = get_irr_rate(conn, source_currency, _tenant_id(), None, fx_cache)
            converted_cost = convert_amount(standard_cost, rate)
            standard_cost_irr = round(converted_cost, 2) if converted_cost is not None else None

        product = {
            'product_id': m['ProductId'],
            'name': _localized(m['descEnglish'], m['ProductNameLocal'], m['descFarsi']),
            'name_en': m['descEnglish'] or '',
            'name_fa': (m['ProductNameLocal'] or '').strip() or m['descFarsi'] or '',
            'uom': m['UOM'] or '',
            'standard_cost': standard_cost,
            'standard_cost_irr': standard_cost_irr,
            'currency': product_currency,
            'procurement_type': m['ProcurementType'] or '',
            'lead_time': m['LeadTime'],
            'min_order_qty': m['MinOrderQty'],
            'safety_stock': m['SafetyStock'],
            'batch_size': m['BatchSize'],
            'scrap_factor': _num(m['ScrapFactor']),
            'is_manufactured': str(m['IsManufactured'] or '') == '1',
            'is_engineering_item': str(m['IsEngineeringItem'] or '') == '1',
            'is_configurable': str(m['IsConfigurable'] or '') == '1',
            'inspection_required': str(m['InspectionRequired'] or '') == '1',
            'quality_risk_level': m['QualityRiskLevel'] or '',
            'quality_criticality': m['QualityCriticality'] or '',
            'costing_method': m['CostingMethod'] or '',
            'planning_priority': m['PlanningPriority'] or '',
            'planning_time_fence_days': m['PlanningTimeFenceDays'] or '',
            'demand_time_fence_days': m['DemandTimeFenceDays'] or '',
            'warranty_months': m['WarrantyMonths'] or '',
            'technical_drawing': m['TechnicalDrawing'] or '',
            'default_warehouse_id': m['DefaultWarehouseID'] or '',
            'default_supplier_id': m['DefaultSupplierID'] or '',
            'rahkaran_part_id': m['RahkaranPartID'],
            'quick_notes': _localized(m['QuickNotes'], m['QuickNotesLocal']),
            'critical_quality_points': _localized(
                m['CriticalQualityPoints'], m['CriticalQualityPointsLocal']),
            'category_code': m['ProductCategoryCode'] or '',
            'category_name': _localized(m['CatName'], m['CatNameLocal']) if m['ProductCategoryCode'] else '',
            'category_description': _localized(
                m['CatDescription'], m['CatDescriptionLocal']) if m['ProductCategoryCode'] else '',
            'created_at': m['created_at'] or '',
            'updated_at': m['updated_at'] or '',
            'modified_by': m['modified_by'] or '',
            'demo_industry_code': m['DemoIndustryCode'] or '',
        }

        return jsonify({
            'product': product,
            'bom': bom,
            'where_used': where_used,
            'inventory': inventory,
            'supplier_prices': supplier_prices,
            'price_history': price_history,
            'projects': projects,
            'stats': {
                'bom_count': len(bom),
                'where_used_count': len(where_used),
                'on_hand_qty': round(on_hand_qty, 4),
                'supplier_count': len(supplier_prices),
                'project_count': len(projects),
            },
        })


@api_bp.route('/products/stats')
def product_stats():
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()

    with engine.connect() as conn:
        total = conn.execute(text("""
            SELECT COUNT(*) FROM t_Product
            WHERE (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        """), {'industry': industry}).fetchone()[0]

        manufactured = conn.execute(text("""
            SELECT COUNT(*) FROM t_Product
            WHERE (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
              AND ProcurementType = 'Manufactured'
        """), {'industry': industry}).fetchone()[0]

        purchased = conn.execute(text("""
            SELECT COUNT(*) FROM t_Product
            WHERE (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
              AND ProcurementType = 'Purchased'
        """), {'industry': industry}).fetchone()[0]

    return jsonify({
        'totalProducts': total,
        'manufactured': manufactured,
        'purchased': purchased,
        'activeProducts': total
    })


@api_bp.route('/products', methods=['POST'])
def create_product():
    data = request.json
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text('''
                INSERT INTO t_Product (
                    ProductId, descEnglish, UOM, StandardCost, ProcurementType,
                    LeadTime, MinOrderQty, SafetyStock, IsManufactured, BatchSize, TechnicalDrawing,
                    DemoIndustryCode
                ) VALUES (
                    :pid, :name, :uom, :cost, :proc,
                    :lead, :minqty, :safety, :isman, :batch, :drawing,
                    :industry
                )
            '''), {
                'pid': data['ProductId'],
                'name': data['descEnglish'],
                'uom': data.get('UOM', 'EA'),
                'cost': str(data.get('StandardCost', 0)),
                'proc': data.get('ProcurementType', 'Manufactured'),
                'lead': str(data.get('LeadTime', 0)),
                'minqty': str(data.get('MinOrderQty', 1)),
                'safety': str(data.get('SafetyStock', 0)),
                'isman': '1' if data.get('ProcurementType') == 'Manufactured' else '0',
                'batch': str(data.get('BatchSize', 1)),
                'drawing': data.get('TechnicalDrawing', ''),
                'industry': session.get('demo_industry', 'valve')
            })
            conn.commit()
        return jsonify({'success': True, 'message': 'Product created'})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/products/<string:product_id>', methods=['PUT'])
def update_product(product_id):
    data = request.json
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text('''
                UPDATE t_Product SET
                    descEnglish = :name,
                    UOM = :uom,
                    StandardCost = :cost,
                    ProcurementType = :proc,
                    LeadTime = :lead,
                    MinOrderQty = :minqty,
                    SafetyStock = :safety,
                    IsManufactured = :isman,
                    BatchSize = :batch,
                    TechnicalDrawing = :drawing
                WHERE ProductId = :pid AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
            '''), {
                'pid': product_id,
                'name': data.get('descEnglish'),
                'uom': data.get('UOM', 'EA'),
                'cost': str(data.get('StandardCost', 0)),
                'proc': data.get('ProcurementType', 'Manufactured'),
                'lead': str(data.get('LeadTime', 0)),
                'minqty': str(data.get('MinOrderQty', 1)),
                'safety': str(data.get('SafetyStock', 0)),
                'isman': '1' if data.get('ProcurementType') == 'Manufactured' else '0',
                'batch': str(data.get('BatchSize', 1)),
                'drawing': data.get('TechnicalDrawing', ''),
                'industry': session.get('demo_industry', 'valve')
            })
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/products/<string:product_id>', methods=['DELETE'])
def delete_product(product_id):
    engine = get_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text('DELETE FROM t_Product WHERE ProductId = :pid'), {'pid': product_id})
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@api_bp.route('/products/import', methods=['POST'])
def import_products_csv():
    file = request.files.get('file')
    if not file:
        return jsonify({'success': False, 'error': 'No file uploaded'}), 400

    tenant_id = session.get('tenant_id', 1)
    if tenant_id == 0:
        return jsonify({
            'success': False,
            'error': 'Super Admin cannot import data. Switch to a specific tenant first.'
        }), 400

    try:
        reader, encoding, delimiter = read_csv_upload(file)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400

    engine = get_engine()
    inserted = updated = skipped = 0
    errors = []

    def _str(row, key, default=''):
        value = row.get(key)
        return default if value is None else str(value).strip()

    def _num_str(row, key, default='0'):
        value = row.get(key)
        if value is None:
            return default
        value = str(value).strip()
        if value == '':
            return default
        try:
            number = float(value)
            return str(int(number)) if number == int(number) else str(number)
        except (ValueError, TypeError):
            return default

    with engine.connect() as conn:
        for line_no, row in enumerate(reader, start=2):
            try:
                pid = _str(row, 'ProductId')
                if not pid:
                    skipped += 1
                    continue

                procurement = _str(row, 'ProcurementType', 'Manufactured') or 'Manufactured'
                is_manufactured = '1' if procurement == 'Manufactured' else '0'

                data = {
                    'descEnglish': _str(row, 'descEnglish'),
                    'descFarsi': _str(row, 'descFarsi'),
                    'UOM': _str(row, 'UOM', 'EA') or 'EA',
                    'StandardCost': _num_str(row, 'StandardCost', '0'),
                    'ProcurementType': procurement,
                    'LeadTime': _num_str(row, 'LeadTime', '0'),
                    'MinOrderQty': _num_str(row, 'MinOrderQty', '1'),
                    'SafetyStock': _num_str(row, 'SafetyStock', '0'),
                    'BatchSize': _num_str(row, 'BatchSize', '1'),
                    'IsManufactured': is_manufactured,
                    'TechnicalDrawing': _str(row, 'TechnicalDrawing'),
                    'WarrantyMonths': _num_str(row, 'WarrantyMonths', '0'),
                    'ProductCategoryCode': _str(row, 'ProductCategoryCode'),
                }

                result = upsert_row(
                    conn,
                    't_Product',
                    {'ProductId': pid},
                    data,
                    tenant_id=tenant_id,
                )
                if result == 'inserted':
                    inserted += 1
                else:
                    updated += 1
            except Exception as e:
                errors.append(f'Line {line_no}: {str(e)}')

        conn.commit()

    return jsonify({
        'success': True,
        'inserted': inserted,
        'updated': updated,
        'skipped': skipped,
        'errors': errors,
        'encoding': encoding,
        'delimiter': delimiter,
    })


@api_bp.route('/products/export')
def export_products_csv():
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT ProductId, descEnglish, descFarsi, UOM, StandardCost,
                   ProcurementType, LeadTime, MinOrderQty, SafetyStock,
                   BatchSize, TechnicalDrawing, WarrantyMonths, ProductCategoryCode
            FROM t_Product
            WHERE (TenantID = :tenant_id OR :tenant_id = 0)
            ORDER BY ProductId
        """), {'tenant_id': tenant_id}).fetchall()
    return write_csv_response(
        rows,
        ['ProductId', 'descEnglish', 'descFarsi', 'UOM', 'StandardCost',
         'ProcurementType', 'LeadTime', 'MinOrderQty', 'SafetyStock',
         'BatchSize', 'TechnicalDrawing', 'WarrantyMonths', 'ProductCategoryCode'],
        'products.csv',
    )


# ==================== ENGINEERING DOCUMENTS ENDPOINTS ====================

def get_project_root():
    """Project root directory (the parent of the Flask app package)."""
    return os.path.dirname(os.path.abspath(current_app.root_path))


def get_upload_folder():
    """Canonical upload folder served by Flask at /static/uploads."""
    upload_path = os.path.join(get_project_root(), 'static', 'uploads')
    os.makedirs(upload_path, exist_ok=True)
    return upload_path


def _relative_upload_path(unique_name):
    """Path stored in the database for a newly saved upload."""
    return 'static/uploads/' + unique_name


def _doc_file_candidates(file_path):
    """Build candidate absolute paths for a stored FilePath.

    Historic rows use different roots (project root vs. app package) and mixed
    separators, so try every sensible combination before giving up.
    """
    raw = str(file_path or '').replace('\\', '/').strip().lstrip('/')
    if not raw:
        return []
    basename = os.path.basename(raw)
    roots = [get_project_root(), os.path.abspath(current_app.root_path)]
    candidates = []
    for root in roots:
        candidates.append(os.path.normpath(os.path.join(root, raw)))
        candidates.append(os.path.normpath(os.path.join(root, 'static', 'uploads', basename)))
    ordered = []
    for c in candidates:
        if c not in ordered:
            ordered.append(c)
    return ordered


def _find_doc_file(file_path):
    """Return the first existing absolute path for a stored FilePath (or None)."""
    for candidate in _doc_file_candidates(file_path):
        if os.path.isfile(candidate):
            return candidate
    return None


def allowed_file(filename):
    ALLOWED_EXTENSIONS = {'pdf', 'doc', 'docx', 'xls', 'xlsx', 'jpg', 'png', 'dwg', 'dxf'}
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


@api_bp.route('/documents/stats')
def document_stats():
    industry, project_id = get_industry_and_project(request)
    doc_type = request.args.get('doc_type')
    project = request.args.get('project')
    checkout = request.args.get('checkout_status')
    engine = get_engine()

    def count_by_status(stat, conn):
        q = "SELECT COUNT(*) FROM t_EngineeringDocument WHERE Status = :stat AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)"
        params = {'stat': stat, 'industry': industry}
        if doc_type:
            q += " AND DocumentType = :type"
            params['type'] = doc_type
        if project:
            q += " AND ProjectID = :proj"
            params['proj'] = project
        if checkout == 'checked_out':
            q += " AND CheckedOutBy IS NOT NULL"
        elif checkout == 'available':
            q += " AND CheckedOutBy IS NULL"
        if project_id and project_id != 'All' and project_id != '':
            q += " AND ProjectID = :proj"
            params['proj'] = project_id
        return conn.execute(text(q), params).fetchone()[0]

    with engine.connect() as conn:
        draft = count_by_status('Draft', conn)
        under_review = count_by_status('Under Review', conn)
        approved = count_by_status('Approved', conn)
        obsolete = count_by_status('Obsolete', conn)
        checked_out = conn.execute(text('''
            SELECT COUNT(*) FROM t_EngineeringDocument
            WHERE CheckedOutBy IS NOT NULL
              AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'industry': industry}).fetchone()[0]

    return jsonify({'draft': draft, 'underReview': under_review, 'approved': approved,
                    'obsolete': obsolete, 'checkedOut': checked_out})


@api_bp.route('/documents')
def get_documents():
    industry, project_id = get_industry_and_project(request)
    doc_type = request.args.get('doc_type')
    status = request.args.get('status')
    checkout = request.args.get('checkout_status')
    project = request.args.get('project')
    search = (request.args.get('search') or '').strip()

    query = '''
        SELECT DocumentID, DocumentNumber, Title, Revision, Status,
               CheckedOutBy, CheckedOutDate, LastModified, DocumentType, ProjectID,
               FilePath, FileName
        FROM t_EngineeringDocument
        WHERE (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
    '''
    params = {'industry': industry}
    if doc_type:
        query += ' AND DocumentType = :type'
        params['type'] = doc_type
    if status:
        query += ' AND Status = :status'
        params['status'] = status
    if checkout == 'checked_out':
        query += ' AND CheckedOutBy IS NOT NULL'
    elif checkout == 'available':
        query += ' AND CheckedOutBy IS NULL'
    if project:
        query += ' AND ProjectID = :proj'
        params['proj'] = project
    if project_id and project_id != 'All' and project_id != '':
        query += ' AND ProjectID = :proj'
        params['proj'] = project_id
    if search:
        query += ' AND (DocumentNumber LIKE :search OR Title LIKE :search)'
        params['search'] = f'%{search}%'

    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text(query), params).fetchall()
        docs = [{
            'id': r[0],
            'docNumber': r[1],
            'title': r[2],
            'revision': r[3],
            'status': r[4],
            'checkedOutBy': r[5],
            'checkedOutDate': r[6],
            'checkedOutDateFormatted': _format_doc_date(r[6]),
            'lastModified': r[7],
            'lastModifiedFormatted': _format_doc_date(r[7]),
            'docType': r[8],
            'projectId': r[9],
            'filePath': r[10],
            'fileName': r[11],
        } for r in rows]
    return jsonify(docs)


@api_bp.route('/documents/<string:doc_id>')
def get_document(doc_id):
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(text('''
            SELECT * FROM t_EngineeringDocument 
            WHERE DocumentID = :id AND (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'id': doc_id, 'industry': industry}).fetchone()
        if not row:
            return jsonify({'error': 'Document not found'}), 404
        doc = {
            'id': row[0],
            'docNumber': row[1],
            'revision': row[16] if len(row) > 16 else row[2],
            'title': row[15] if len(row) > 15 else '',
            'status': row[8],
            'checkedOutBy': row[17] if len(row) > 17 else None,
            'checkedOutDate': row[18] if len(row) > 18 else None,
            'fileName': row[19] if len(row) > 19 else '',
            'filePath': row[7],
            'docType': row[4],
            'projectId': row[21] if len(row) > 21 else None,
            'notes': row[14]
        }
    return jsonify(doc)


@api_bp.route('/documents', methods=['POST'])
def create_document():
    data = request.form
    file = request.files.get('file')
    if not file or not allowed_file(file.filename):
        return jsonify({'error': 'Invalid or missing file'}), 400

    filename = secure_filename(file.filename)
    unique_name = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{filename}"
    upload_folder = get_upload_folder()
    file.save(os.path.join(upload_folder, unique_name))
    file_path = _relative_upload_path(unique_name)

    engine = get_engine()
    industry = session.get('demo_industry', 'valve')
    tenant_id = session.get('tenant_id', 1)
    doc_number = (data.get('docNumber') or '').strip() or f'DOC-{datetime.now().strftime("%Y%m%d%H%M%S")}'
    title = (data.get('title') or '').strip() or filename
    with engine.connect() as conn:
        new_id = _new_id()
        conn.execute(text('''
            INSERT INTO t_EngineeringDocument (
                DocumentID, DocumentNumber, Title, Revision, Status, DocumentType, ProjectID,
                FileName, FilePath, LastModified, CreatedDateKey, DemoIndustryCode, TenantID
            ) VALUES (
                :did, :num, :title, '1', 'Draft', :type, :proj,
                :fname, :fpath, :modified, :datekey, :industry, :tenant
            )
        '''), {
            'did': new_id,
            'num': doc_number,
            'title': title,
            'type': data.get('docType', 'Drawing'),
            'proj': data.get('projectId'),
            'fname': filename,
            'fpath': file_path,
            'modified': datetime.now().isoformat(),
            'datekey': str(get_today_key()),
            'industry': industry,
            'tenant': tenant_id
        })
        conn.commit()
    return jsonify({'success': True, 'message': 'Document created', 'documentId': new_id})


@api_bp.route('/documents/upload', methods=['POST'])
def upload_document_alias():
    """Alias for POST /documents — the frontend historically posted here."""
    return create_document()


@api_bp.route('/documents/<string:doc_id>/checkout', methods=['POST'])
def checkout_document(doc_id):
    user = request.json.get('user', 'unknown')
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(text('''
            SELECT CheckedOutBy FROM t_EngineeringDocument 
            WHERE DocumentID = :id
        '''), {'id': doc_id}).fetchone()
        if row and row[0]:
            return jsonify({'error': f'Document already checked out by {row[0]}'}), 409
        conn.execute(text('''
            UPDATE t_EngineeringDocument SET CheckedOutBy = :user, CheckedOutDate = :date
            WHERE DocumentID = :id
        '''), {'user': user, 'date': datetime.now().isoformat(), 'id': doc_id})
        conn.commit()
    return jsonify({'success': True, 'message': 'Checked out'})


@api_bp.route('/documents/<string:doc_id>/checkin', methods=['POST'])
def checkin_document(doc_id):
    user = request.form.get('user', 'unknown')
    notes = request.form.get('notes', '')
    file = request.files.get('file')
    engine = get_engine()
    with engine.connect() as conn:
        if file and allowed_file(file.filename):
            filename = secure_filename(file.filename)
            unique_name = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{filename}"
            upload_folder = get_upload_folder()
            file.save(os.path.join(upload_folder, unique_name))
            file_path = _relative_upload_path(unique_name)

            curr_rev = conn.execute(text("SELECT Revision FROM t_EngineeringDocument WHERE DocumentID = :id"), {'id': doc_id}).fetchone()[0]
            try:
                new_rev = str(int(curr_rev or 0) + 1)
            except (TypeError, ValueError):
                new_rev = '2'

            conn.execute(text('''
                UPDATE t_EngineeringDocument SET
                    Revision = :new_rev, FileName = :fname, FilePath = :fpath,
                    LastModified = :date, CheckedOutBy = NULL, CheckedOutDate = NULL
                WHERE DocumentID = :id
            '''), {'new_rev': new_rev, 'fname': filename, 'fpath': file_path,
                   'date': datetime.now().isoformat(), 'id': doc_id})

            conn.execute(text('''
                INSERT INTO t_DocumentRevisions
                (RevisionID, DocumentID, RevisionNumber, ChangeReason, FilePath, CreatedDate, CreatedBy)
                VALUES (:rid, :did, :rev, :notes, :path, :date, :by)
            '''), {'rid': _new_id(), 'did': doc_id, 'rev': new_rev,
                   'notes': notes, 'path': file_path,
                   'date': datetime.now().isoformat(),
                   'by': session.get('username') or session.get('user_id') or user})
        else:
            conn.execute(text('''
                UPDATE t_EngineeringDocument SET CheckedOutBy = NULL, CheckedOutDate = NULL
                WHERE DocumentID = :id
            '''), {'id': doc_id})
        conn.commit()
    return jsonify({'success': True, 'message': 'Checked in'})


@api_bp.route('/documents/<string:doc_id>/share', methods=['POST'])
def share_document(doc_id):
    import hashlib
    import secrets

    tenant_id = session.get('tenant_id', 1)
    if tenant_id == 0:
        return jsonify({'error': 'Super Admin cannot share documents. Switch to a tenant.'}), 400

    data = request.get_json(silent=True) or {}

    recipient_name = (data.get('recipientName') or '').strip()
    if not recipient_name:
        return jsonify({'error': 'recipientName is required'}), 400

    recipient_email = (data.get('recipientEmail') or '').strip() or None
    purpose = (data.get('purpose') or '').strip() or 'For review'

    expiry = data.get('expiryDate') or data.get('externalExpiryDate')
    if not expiry:
        return jsonify({'error': 'expiryDate is required (YYYYMMDD or YYYY-MM-DD)'}), 400
    try:
        expiry = str(expiry).strip()
        expiry = (datetime.strptime(expiry, '%Y-%m-%d') if '-' in expiry
                  else datetime.strptime(expiry, '%Y%m%d')).strftime('%Y%m%d')
    except ValueError:
        return jsonify({'error': 'Invalid expiryDate; use YYYYMMDD or YYYY-MM-DD'}), 400

    password = (data.get('password') or '').strip()
    password_hash = hashlib.sha256(password.encode('utf-8')).hexdigest() if password else None

    token = secrets.token_urlsafe(24)

    engine = get_engine()
    with engine.connect() as conn:
        doc = conn.execute(text("""
            SELECT DocumentID FROM t_EngineeringDocument
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
        """), {'id': doc_id, 't': tenant_id}).fetchone()
        if not doc:
            return jsonify({'error': 'Document not found for this tenant'}), 404

        conn.execute(text("""
            UPDATE t_EngineeringDocument
            SET ShareToken = :tok, SharePassword = :pwd,
                IsExternallyShared = '1', ExternalExpiryDate = :exp
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
        """), {'tok': token, 'pwd': password_hash, 'exp': expiry, 'id': doc_id, 't': tenant_id})

        share_id = _new_id()
        user_id = session.get('username') or session.get('user_id') or 'user'
        # A document has one active share token, so supersede earlier links.
        conn.execute(text("""
            UPDATE t_DocumentShareLog
            SET RevokedAt = :now
            WHERE DocumentID = :id AND TenantID = :t AND RevokedAt IS NULL
        """), {'now': datetime.now().isoformat(), 'id': doc_id, 't': tenant_id})
        conn.execute(text("""
            INSERT INTO t_DocumentShareLog
                (ShareLogID, DocumentID, TenantID, Token,
                 RecipientName, RecipientEmail, Purpose,
                 SharedBy, CreatedAt, ExpiresAt)
            VALUES
                (:sid, :did, :tid, :tok,
                 :rname, :remail, :purpose,
                 :sharedby, :sharedat, :expires)
        """), {
            'sid': share_id, 'did': doc_id, 'tid': tenant_id, 'tok': token,
            'rname': recipient_name, 'remail': recipient_email, 'purpose': purpose,
            'sharedby': user_id, 'sharedat': datetime.now().isoformat(),
            'expires': expiry,
        })
        conn.commit()

    share_url = request.host_url.rstrip('/') + '/api/bom/external/doc/' + token
    return jsonify({
        'success': True,
        'shareId': share_id,
        'token': token,
        'url': share_url,
        'expiresAt': expiry,
        'passwordSet': bool(password_hash),
        'recipientName': recipient_name,
        'recipientEmail': recipient_email,
        'purpose': purpose,
    })


@api_bp.route('/documents/<string:doc_id>/shares', methods=['GET'])
def get_document_shares(doc_id):
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        doc = conn.execute(text("""
            SELECT DocumentID FROM t_EngineeringDocument
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
        """), {'id': doc_id, 't': tenant_id}).fetchone()
        if not doc:
            return jsonify({'error': 'Document not found for this tenant'}), 404

        rows = conn.execute(text("""
            SELECT ShareLogID, Token, RecipientName, RecipientEmail, Purpose,
                   SharedBy, CreatedAt, ExpiresAt, RevokedAt
            FROM t_DocumentShareLog
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
            ORDER BY CreatedAt DESC
        """), {'id': doc_id, 't': tenant_id}).fetchall()

    return jsonify([{
        'shareId': r[0],
        'token': r[1],
        'recipientName': r[2],
        'recipientEmail': r[3],
        'purpose': r[4],
        'sharedBy': r[5],
        'sharedAt': r[6],
        'sharedAtFormatted': _format_doc_date(r[6]),
        'expiresAt': r[7],
        'expiresAtFormatted': _format_doc_date(r[7]),
        'revokedAt': r[8],
        'revoked': bool(r[8]),
    } for r in rows])


@api_bp.route('/documents/<string:doc_id>/revoke-share', methods=['POST'])
def revoke_document_share(doc_id):
    tenant_id = session.get('tenant_id', 1)
    if tenant_id == 0:
        return jsonify({'error': 'Super Admin cannot revoke. Switch to a tenant.'}), 400

    engine = get_engine()
    with engine.connect() as conn:
        result = conn.execute(text("""
            UPDATE t_EngineeringDocument
            SET ShareToken = NULL, SharePassword = NULL,
                IsExternallyShared = '0', ExternalExpiryDate = NULL
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
        """), {'id': doc_id, 't': tenant_id})
        conn.commit()
        if result.rowcount == 0:
            return jsonify({'error': 'Document not found for this tenant'}), 404

        conn.execute(text("""
            UPDATE t_DocumentShareLog
            SET RevokedAt = :now
            WHERE DocumentID = :id AND TenantID = :t AND RevokedAt IS NULL
        """), {'now': datetime.now().isoformat(), 'id': doc_id, 't': tenant_id})
        conn.commit()

    return jsonify({'success': True})


@api_bp.route('/documents/<string:doc_id>/download', methods=['GET'])
def download_document(doc_id):
    """Download the file for an authenticated tenant user. No lock, no checkout."""
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT FilePath, FileName FROM t_EngineeringDocument
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
        """), {'id': doc_id, 't': tenant_id}).fetchone()
        if not row:
            return jsonify({'error': 'Document not found for this tenant'}), 404
        file_path, file_name = row
        if not file_path:
            return jsonify({'error': 'No file attached to this document'}), 404
        full_path = _find_doc_file(file_path)
        if not full_path:
            candidates = _doc_file_candidates(file_path)
            return jsonify({'error': 'File missing on server',
                            'expected_path': candidates[0] if candidates else file_path}), 404
        return send_file(
            full_path,
            as_attachment=True,
            download_name=file_name or os.path.basename(full_path)
        )


@api_bp.route('/documents/<string:doc_id>/revisions', methods=['GET'])
def get_document_revisions(doc_id):
    """Version history: every check-in with a new file creates one row."""
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        doc = conn.execute(text("""
            SELECT DocumentID FROM t_EngineeringDocument
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
        """), {'id': doc_id, 't': tenant_id}).fetchone()
        if not doc:
            return jsonify({'error': 'Document not found for this tenant'}), 404

        rows = conn.execute(text("""
            SELECT RevisionID, RevisionNumber, ChangeReason, FilePath, CreatedDate, CreatedBy
            FROM t_DocumentRevisions
            WHERE DocumentID = :id
            ORDER BY TRY_CAST(RevisionNumber AS INT) DESC
        """), {'id': doc_id}).fetchall()

    return jsonify([{
        'revisionId': r[0],
        'revisionNumber': r[1],
        'changeReason': r[2],
        'filePath': r[3],
        'createdDate': r[4],
        'createdDateFormatted': _format_doc_date(r[4]),
        'createdBy': r[5],
    } for r in rows])


@api_bp.route('/external/doc/<string:token>', methods=['GET', 'POST'])
def external_download_by_token(token):
    import hashlib

    password = ''
    if request.method == 'POST':
        password = (request.get_json(silent=True) or {}).get('password', '') or ''

    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT DocumentID, FilePath, FileName, SharePassword, ExternalExpiryDate
            FROM t_EngineeringDocument
            WHERE ShareToken = :tok AND IsExternallyShared = '1'
        """), {'tok': token}).fetchone()

        if not row:
            return jsonify({'error': 'Invalid or revoked share link'}), 404

        doc_id, file_path, file_name, pw_hash, expiry = row

        today = get_today_key()
        if expiry:
            try:
                if int(str(expiry).strip()) < today:
                    return jsonify({'error': 'Share link has expired'}), 410
            except (ValueError, TypeError):
                pass

        if pw_hash:
            if not password:
                return jsonify({'error': 'Password required', 'passwordRequired': True}), 401
            if hashlib.sha256(password.encode('utf-8')).hexdigest() != pw_hash:
                return jsonify({'error': 'Invalid password'}), 401

        if not file_path:
            return jsonify({'error': 'File not attached to this document'}), 404

        full_path = _find_doc_file(file_path)
        if not full_path:
            return jsonify({'error': 'File missing on server'}), 404

        return send_file(
            full_path,
            as_attachment=True,
            download_name=file_name or os.path.basename(full_path)
        )


@api_bp.route('/documents/<string:doc_id>/comments', methods=['GET'])
def get_document_comments(doc_id):
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        doc = conn.execute(text("""
            SELECT DocumentID FROM t_EngineeringDocument
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
        """), {'id': doc_id, 't': tenant_id}).fetchone()
        if not doc:
            return jsonify({'error': 'Document not found for this tenant'}), 404

        rows = conn.execute(text("""
            SELECT CommentID, UserID, Comment, RevisionNumber, CreatedAt
            FROM t_DocumentComment
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
            ORDER BY CreatedAt DESC
        """), {'id': doc_id, 't': tenant_id}).fetchall()

    return jsonify([{
        'commentId': r[0],
        'userId': r[1],
        'comment': r[2],
        'revisionNumber': r[3],
        'createdAt': r[4],
        'createdAtFormatted': _format_doc_date(r[4]),
    } for r in rows])


@api_bp.route('/documents/<string:doc_id>/comments', methods=['POST'])
def add_document_comment(doc_id):
    tenant_id = session.get('tenant_id', 1)
    if tenant_id == 0:
        return jsonify({'error': 'Super Admin cannot comment. Switch to a tenant.'}), 400

    if len(doc_id) > 200:
        return jsonify({'error': 'DocumentID too long (max 200 chars)'}), 400

    data = request.get_json(silent=True) or {}
    comment = (data.get('comment') or '').strip()
    if not comment:
        return jsonify({'error': 'Comment text is required'}), 400
    if len(comment) > 8000:
        return jsonify({'error': 'Comment too long (max 8000 chars)'}), 400

    revision = (data.get('revisionNumber') or '').strip() or None
    user_id = session.get('username') or session.get('user_id') or 'user'

    engine = get_engine()
    with engine.connect() as conn:
        doc = conn.execute(text("""
            SELECT DocumentID FROM t_EngineeringDocument
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
        """), {'id': doc_id, 't': tenant_id}).fetchone()
        if not doc:
            return jsonify({'error': 'Document not found for this tenant'}), 404

        new_id = _new_id()
        now = datetime.now().isoformat()
        conn.execute(text("""
            INSERT INTO t_DocumentComment
                (CommentID, DocumentID, TenantID, UserID, Comment, RevisionNumber, CreatedAt)
            VALUES (:cid, :did, :tid, :uid, :cmt, :rev, :ts)
        """), {
            'cid': new_id, 'did': doc_id, 'tid': tenant_id,
            'uid': user_id, 'cmt': comment, 'rev': revision, 'ts': now
        })
        conn.commit()

    return jsonify({'success': True, 'commentId': new_id, 'createdAt': now})


@api_bp.route('/documents/<string:doc_id>/subscribe', methods=['POST'])
def subscribe_document(doc_id):
    user_id = request.json.get('userId', 1)
    engine = get_engine()
    with engine.connect() as conn:
        exists = conn.execute(
            text("SELECT SettingID FROM t_NotificationSettings "
                 "WHERE UserID = :uid AND Module = 'Engineering' AND EventType = :evt"),
            {'uid': user_id, 'evt': f'DocumentChange:{doc_id}'}
        ).fetchone()
        if not exists:
            conn.execute(text('''
                INSERT INTO t_NotificationSettings
                (SettingID, UserID, NotificationType, Module, EventType, IsEnabled, CreatedAt)
                VALUES (:sid, :uid, 'InApp', 'Engineering', :evt, '1', :now)
            '''), {'sid': _new_id(), 'uid': user_id,
                   'evt': f'DocumentChange:{doc_id}',
                   'now': datetime.now().isoformat()})
            conn.commit()
    return jsonify({'success': True, 'message': 'Subscribed to document changes'})


@api_bp.route('/documents/<string:doc_id>/unsubscribe', methods=['POST'])
def unsubscribe_document(doc_id):
    user_id = request.json.get('userId', 1)
    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(
            text("DELETE FROM t_NotificationSettings WHERE UserID = :uid AND Module = 'Engineering' AND EventType = :evt"),
            {'uid': user_id, 'evt': f'DocumentChange:{doc_id}'}
        )
        conn.commit()
    return jsonify({'success': True})


@api_bp.route('/documents/import', methods=['POST'])
def import_documents_csv():
    file = request.files.get('file')
    if not file:
        return jsonify({'error': 'No file'}), 400
    stream = io.StringIO(file.stream.read().decode('UTF8'), newline=None)
    reader = csv.DictReader(stream)
    engine = get_engine()
    industry = session.get('demo_industry', 'valve')
    today_key = str(get_today_key())
    with engine.connect() as conn:
        for row in reader:
            num = row.get('DocumentNumber')
            if not num:
                continue
            exists = conn.execute(
                text("SELECT DocumentID FROM t_EngineeringDocument WHERE DocumentNumber = :num"),
                {'num': num}
            ).fetchone()
            if exists:
                continue
            conn.execute(text('''
                INSERT INTO t_EngineeringDocument (
                    DocumentID, DocumentNumber, Title, Revision, Status, DocumentType, ProjectID,
                    CreatedDateKey, DemoIndustryCode
                ) VALUES (
                    :did, :num, :title, '1', 'Draft', :type, :proj,
                    :datekey, :industry
                )
            '''), {
                'did': _new_id(),
                'num': num,
                'title': row.get('Title', ''),
                'type': row.get('DocumentType', 'Drawing'),
                'proj': row.get('ProjectID') or None,
                'datekey': today_key,
                'industry': industry
            })
        conn.commit()
    return jsonify({'success': True})


@api_bp.route('/documents/export')
def export_documents_csv():
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text('''
            SELECT DocumentNumber, Title, Revision, Status, DocumentType, ProjectID 
            FROM t_EngineeringDocument 
            WHERE (DemoIndustryCode = :industry OR DemoIndustryCode IS NULL)
        '''), {'industry': industry}).fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['DocumentNumber', 'Title', 'Revision', 'Status', 'DocumentType', 'ProjectID'])
    writer.writerows(rows)
    response = Response(output.getvalue(), mimetype='text/csv')
    response.headers['Content-Disposition'] = 'attachment; filename=engineering_documents.csv'
    return response


# ==================== DOCUMENT CIRCULATION (Phase 2) ====================

@api_bp.route('/users')
def get_tenant_users():
    """Recipient dropdown for circulation. Tenant-scoped, super-admin gets []."""
    tenant_id = session.get('tenant_id', 1)
    if tenant_id == 0:
        return jsonify({'users': [], 'hint': 'Switch to a specific tenant to list users.'})
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT UserID, Username, FullName, FullNameLocal, Department, Email, UserType
            FROM t_Users
            WHERE TenantID = :t AND IsActive = '1'
            ORDER BY FullName, Username
        """), {'t': tenant_id}).fetchall()
    return jsonify({'users': [{
        'userId': r[0], 'username': r[1],
        'fullName': r[2] or r[1],
        'fullNameLocal': r[3] or '',
        'department': r[4] or '',
        'email': r[5] or '',
        'userType': r[6] or 'Internal',
    } for r in rows]})


@api_bp.route('/documents/<string:doc_id>/circulate', methods=['POST'])
def circulate_document(doc_id):
    tenant_id = session.get('tenant_id', 1)
    if tenant_id == 0:
        return jsonify({'error': 'Super Admin cannot circulate documents. Switch to a specific tenant.'}), 400

    data = request.get_json(silent=True) or {}
    to_user_id = (data.get('toUserId') or '').strip()
    comment = (data.get('comment') or '').strip()
    subject = (data.get('subject') or '').strip() or None
    thread_id = (data.get('threadId') or '').strip() or None

    if not to_user_id:
        return jsonify({'error': 'toUserId is required'}), 400
    if not comment:
        return jsonify({'error': 'comment is required'}), 400

    engine = get_engine()
    now_iso = datetime.now().isoformat()
    from_user = session.get('username') or session.get('user_id') or 'user'

    with engine.connect() as conn:
        doc = conn.execute(text("""
            SELECT DocumentNumber FROM t_EngineeringDocument
            WHERE DocumentID = :id AND TenantID = :t
        """), {'id': doc_id, 't': tenant_id}).fetchone()
        if not doc:
            return jsonify({'error': 'Document not found for this tenant'}), 404

        recipient = conn.execute(text("""
            SELECT UserID FROM t_Users
            WHERE UserID = :u AND TenantID = :t AND IsActive = '1'
        """), {'u': to_user_id, 't': tenant_id}).fetchone()
        if not recipient:
            return jsonify({'error': 'Recipient not found in your tenant'}), 400

        if thread_id:
            t_row = conn.execute(text("""
                SELECT ThreadID FROM t_DocumentCirculationThread
                WHERE ThreadID = :tid AND DocumentID = :did AND TenantID = :t
            """), {'tid': thread_id, 'did': doc_id, 't': tenant_id}).fetchone()
            if not t_row:
                return jsonify({'error': 'Thread not found for this document'}), 404
        else:
            thread_id = _new_id()
            conn.execute(text("""
                INSERT INTO t_DocumentCirculationThread
                    (ThreadID, DocumentID, TenantID, Subject, CreatedBy, CreatedAt, IsActive)
                VALUES (:tid, :did, :t, :subj, :by, :now, '1')
            """), {'tid': thread_id, 'did': doc_id, 't': tenant_id,
                   'subj': subject or f"Circulation — {doc[0]}",
                   'by': from_user, 'now': now_iso})

        line_id = _new_id()
        conn.execute(text("""
            INSERT INTO t_DocumentCirculationLine
                (LineID, ThreadID, FromUserID, ToUserID, Comment, SentAt, ReadAt, ActionTaken)
            VALUES (:lid, :tid, :from, :to, :comment, :now, NULL, NULL)
        """), {'lid': line_id, 'tid': thread_id, 'from': from_user,
               'to': to_user_id, 'comment': comment, 'now': now_iso})
        conn.commit()

    return jsonify({'success': True, 'threadId': thread_id, 'lineId': line_id})


@api_bp.route('/documents/<string:doc_id>/circulations', methods=['GET'])
def get_document_circulations(doc_id):
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        doc = conn.execute(text("""
            SELECT DocumentID FROM t_EngineeringDocument
            WHERE DocumentID = :id AND (TenantID = :t OR :t = 0)
        """), {'id': doc_id, 't': tenant_id}).fetchone()
        if not doc:
            return jsonify({'error': 'Document not found for this tenant'}), 404

        rows = conn.execute(text("""
            SELECT th.ThreadID, th.Subject, th.CreatedAt,
                   l.LineID, l.FromUserID, l.ToUserID, l.Comment,
                   l.SentAt, l.ReadAt, l.ActionTaken,
                   fu.FullName AS FromName, tu.FullName AS ToName
            FROM t_DocumentCirculationThread th
            JOIN t_DocumentCirculationLine l ON l.ThreadID = th.ThreadID
            LEFT JOIN t_Users fu ON fu.UserID = l.FromUserID
            LEFT JOIN t_Users tu ON tu.UserID = l.ToUserID
            WHERE th.DocumentID = :did AND (th.TenantID = :t OR :t = 0)
            ORDER BY th.CreatedAt DESC, l.SentAt ASC
        """), {'did': doc_id, 't': tenant_id}).fetchall()

    threads = {}
    for r in rows:
        tid = r[0]
        if tid not in threads:
            threads[tid] = {
                'threadId': tid, 'subject': r[1],
                'createdAt': r[2], 'createdAtFormatted': _format_doc_date(r[2]),
                'lines': [],
            }
        threads[tid]['lines'].append({
            'lineId': r[3], 'fromUserId': r[4], 'toUserId': r[5],
            'fromName': r[10] or r[4], 'toName': r[11] or r[5],
            'comment': r[6],
            'sentAt': r[7], 'sentAtFormatted': _format_doc_date(r[7]),
            'readAt': r[8], 'readAtFormatted': _format_doc_date(r[8]),
            'actionTaken': r[9],
            'read': bool(r[8]),
        })
    return jsonify(list(threads.values()))


@api_bp.route('/circulations/<string:line_id>/read', methods=['POST'])
def mark_circulation_read(line_id):
    """Recipient marks a line as read. Only the ToUser (same tenant) may do this."""
    tenant_id = session.get('tenant_id', 1)
    if tenant_id == 0:
        return jsonify({'error': 'Super Admin cannot modify circulation. Switch to a tenant.'}), 400
    current_user = session.get('username') or session.get('user_id')
    if not current_user:
        return jsonify({'error': 'Not authenticated'}), 401

    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT l.LineID, l.ToUserID, th.TenantID
            FROM t_DocumentCirculationLine l
            JOIN t_DocumentCirculationThread th ON th.ThreadID = l.ThreadID
            WHERE l.LineID = :lid
        """), {'lid': line_id}).fetchone()
        if not row:
            return jsonify({'error': 'Line not found'}), 404
        if row[2] != tenant_id:
            return jsonify({'error': 'Line not found for this tenant'}), 404
        if row[1] != current_user:
            return jsonify({'error': 'Only the recipient can mark this read'}), 403

        conn.execute(text("""
            UPDATE t_DocumentCirculationLine
            SET ReadAt = :now
            WHERE LineID = :lid AND ReadAt IS NULL
        """), {'now': datetime.now().isoformat(), 'lid': line_id})
        conn.commit()
    return jsonify({'success': True})


# ==================== PROJECTS LIST (dropdown) ====================

@api_bp.route('/projects')
def get_projects():
    """List projects for the current tenant, for dropdowns."""
    tenant_id = session.get('tenant_id', 1)
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT ProjectID, ProjectName FROM t_Project
            WHERE (TenantID = :t OR :t = 0)
            ORDER BY ProjectName
        """), {'t': tenant_id}).fetchall()
    return jsonify([{'projectId': r[0], 'projectName': r[1]} for r in rows])


# ==================== DOCUMENT CONTROL (WORKFLOW) ENDPOINTS ====================

@api_bp.route('/document-control/stats')
def doc_control_stats():
    current_user = request.args.get('user', 'Current User')
    industry = session.get('demo_industry', 'valve')
    engine = get_engine()
    today_key = str(get_today_key())
    with engine.connect() as conn:
        pending = conn.execute(text('''
            SELECT COUNT(*) FROM t_Workflow w
            JOIN t_EngineeringDocument d ON w.EntityID = d.DocumentID
            WHERE w.EntityType = 'Document'
              AND w.AssignedTo = :user
              AND w.Status NOT IN ('Completed', 'Rejected')
              AND (d.DemoIndustryCode = :industry OR d.DemoIndustryCode IS NULL)
        '''), {'user': current_user, 'industry': industry}).fetchone()[0]

        overdue = conn.execute(text('''
            SELECT COUNT(*) FROM t_Workflow w
            JOIN t_EngineeringDocument d ON w.EntityID = d.DocumentID
            WHERE w.EntityType = 'Document'
              AND w.Status NOT IN ('Completed', 'Rejected')
              AND w.DueDateKey IS NOT NULL AND w.DueDateKey < :today
              AND (d.DemoIndustryCode = :industry OR d.DemoIndustryCode IS NULL)
        '''), {'today': today_key, 'industry': industry}).fetchone()[0]
    return jsonify({'pendingMyApproval': pending, 'overdueReviews': overdue})


@api_bp.route('/document-control/tasks')
def get_document_tasks():
    industry = session.get('demo_industry', 'valve')
    doc_type = request.args.get('doc_type')
    pending_action = request.args.get('pending_action')
    assignee = request.args.get('assignee')

    query = '''
        SELECT w.WorkflowID, w.EntityID, d.DocumentNumber, d.Title, d.Revision,
               w.Status, w.AssignedTo, w.DueDateKey
        FROM t_Workflow w
        JOIN t_EngineeringDocument d ON w.EntityID = d.DocumentID
        WHERE w.EntityType = 'Document'
          AND (d.DemoIndustryCode = :industry OR d.DemoIndustryCode IS NULL)
    '''
    params = {'industry': industry}
    if doc_type:
        query += ' AND d.DocumentType = :type'
        params['type'] = doc_type
    if pending_action:
        query += ' AND w.Status = :state'
        params['state'] = pending_action
    if assignee:
        query += ' AND w.AssignedTo = :assignee'
        params['assignee'] = assignee
    query += ' ORDER BY w.DueDateKey ASC'

    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text(query), params).fetchall()
        tasks = [{
            'instanceId': r[0],
            'docId': r[1],
            'docNumber': r[2],
            'title': r[3],
            'revision': r[4],
            'pendingAction': r[5],
            'assignedTo': r[6],
            'dueDate': r[7]
        } for r in rows]
    return jsonify(tasks)


@api_bp.route('/document-control/approve/<string:instance_id>', methods=['POST'])
def approve_document(instance_id):
    comments = request.json.get('comments', '')
    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(text('''
            UPDATE t_Workflow
            SET Status = 'Completed', CompletedDateKey = :date, Description = :comments
            WHERE WorkflowID = :id
        '''), {'id': instance_id, 'date': str(get_today_key()), 'comments': comments})
        row = conn.execute(text('SELECT EntityID FROM t_Workflow WHERE WorkflowID = :id'), {'id': instance_id}).fetchone()
        if row:
            conn.execute(text('''
                UPDATE t_EngineeringDocument SET Status = 'Approved'
                WHERE DocumentID = :did
            '''), {'did': row[0]})
        conn.commit()
    return jsonify({'success': True, 'message': 'Document approved'})


# ==================== DOCUMENT TYPES & PROJECT REQUIREMENTS ====================

@api_bp.route('/document-types')
def get_document_types():
    tenant_id = _tenant_id()
    active_only = request.args.get('active_only', 'true').lower() != 'false'
    query = """
        SELECT DocumentTypeID, Code, Name, Category, Description, IsActive,
               CreatedDateKey, ModifiedDateKey, NameLocal, DescriptionLocal,
               CategoryLocal, TenantID
        FROM t_DocumentType
        WHERE (TenantID = :tenant_id OR TenantID IS NULL OR :tenant_id = 0)
    """
    params = {'tenant_id': tenant_id}
    if active_only:
        query += " AND IsActive = '1'"
    query += " ORDER BY Category, Name"
    with get_engine().connect() as conn:
        rows = conn.execute(text(query), params).fetchall()
    return jsonify([{
        'documentTypeId': r[0], 'code': r[1], 'name': r[2], 'category': r[3],
        'description': r[4], 'isActive': r[5], 'createdDateKey': r[6],
        'modifiedDateKey': r[7], 'nameLocal': r[8], 'descriptionLocal': r[9],
        'categoryLocal': r[10], 'tenantId': r[11]
    } for r in rows])


@api_bp.route('/document-types', methods=['POST'])
def create_document_type():
    data = request.get_json(silent=True) or {}
    code, name = (data.get('code') or '').strip(), (data.get('name') or '').strip()
    if not code or not name:
        return jsonify({'error': 'code and name are required'}), 400
    tenant_id, new_id, today = _tenant_id(), _new_id(), str(get_today_key())
    with get_engine().begin() as conn:
        exists = conn.execute(text("""
            SELECT DocumentTypeID FROM t_DocumentType
            WHERE Code = :code
              AND (TenantID = :tenant_id OR TenantID IS NULL OR :tenant_id = 0)
        """), {'code': code, 'tenant_id': tenant_id}).fetchone()
        if exists:
            return jsonify({'error': 'Document type code already exists'}), 409
        conn.execute(text("""
            INSERT INTO t_DocumentType
            (DocumentTypeID, Code, Name, Category, Description, IsActive,
             CreatedDateKey, ModifiedDateKey, NameLocal, DescriptionLocal,
             CategoryLocal, TenantID)
            VALUES (:id, :code, :name, :category, :description, :active,
                    :today, :today, :name_local, :description_local,
                    :category_local, :tenant_id)
        """), {
            'id': new_id, 'code': code, 'name': name,
            'category': data.get('category'), 'description': data.get('description'),
            'active': '1' if data.get('isActive', True) else '0', 'today': today,
            'name_local': data.get('nameLocal'),
            'description_local': data.get('descriptionLocal'),
            'category_local': data.get('categoryLocal'), 'tenant_id': tenant_id
        })
    return jsonify({'success': True, 'documentTypeId': new_id}), 201


@api_bp.route('/document-types/<string:type_id>', methods=['PUT', 'DELETE'])
def update_or_delete_document_type(type_id):
    tenant_id = _tenant_id()
    with get_engine().begin() as conn:
        exists = conn.execute(text("""
            SELECT DocumentTypeID FROM t_DocumentType
            WHERE DocumentTypeID = :id
              AND (TenantID = :tenant_id OR :tenant_id = 0)
        """), {'id': type_id, 'tenant_id': tenant_id}).fetchone()
        if not exists:
            return jsonify({'error': 'Document type not found for this tenant'}), 404
        if request.method == 'DELETE':
            used = conn.execute(text("""
                SELECT TOP 1 ProjectDocumentTypeID FROM t_ProjectDocumentType
                WHERE DocumentTypeID = :id
            """), {'id': type_id}).fetchone()
            if used:
                return jsonify({'error': 'Document type is assigned to a project; deactivate it instead'}), 409
            conn.execute(text("""
                DELETE FROM t_DocumentType WHERE DocumentTypeID = :id
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """), {'id': type_id, 'tenant_id': tenant_id})
            return jsonify({'success': True})
        data = request.get_json(silent=True) or {}
        fields = {'code':'Code', 'name':'Name', 'category':'Category',
                  'description':'Description', 'nameLocal':'NameLocal',
                  'descriptionLocal':'DescriptionLocal', 'categoryLocal':'CategoryLocal'}
        updates = {col: data[key] for key, col in fields.items() if key in data}
        if 'isActive' in data:
            updates['IsActive'] = '1' if data['isActive'] else '0'
        if not updates:
            return jsonify({'error': 'No editable fields supplied'}), 400
        if ('code' in data and not str(data['code']).strip()) or ('name' in data and not str(data['name']).strip()):
            return jsonify({'error': 'code and name cannot be empty'}), 400
        sets = ', '.join(f'{col} = :{col}' for col in updates)
        params = dict(updates, id=type_id, tenant_id=tenant_id, today=str(get_today_key()))
        conn.execute(text(f"""
            UPDATE t_DocumentType SET {sets}, ModifiedDateKey = :today
            WHERE DocumentTypeID = :id
              AND (TenantID = :tenant_id OR :tenant_id = 0)
        """), params)
    return jsonify({'success': True})


@api_bp.route('/projects/<string:project_id>/document-types')
def get_project_document_types(project_id):
    tenant_id = _tenant_id()
    with get_engine().connect() as conn:
        rows = conn.execute(text("""
            SELECT x.ProjectDocumentTypeID, x.ProjectID, x.DocumentTypeID,
                   x.IsRequired, x.MaxRevisions, x.WorkflowStep,
                   x.CreatedDateKey, x.ModifiedDateKey,
                   d.Code, d.Name, d.Category, d.NameLocal
            FROM t_ProjectDocumentType x
            JOIN t_Project p ON p.ProjectID = x.ProjectID
            LEFT JOIN t_DocumentType d ON d.DocumentTypeID = x.DocumentTypeID
            WHERE x.ProjectID = :project_id
              AND (p.TenantID = :tenant_id OR :tenant_id = 0)
              AND (d.TenantID = :tenant_id OR d.TenantID IS NULL
                   OR d.DocumentTypeID IS NULL OR :tenant_id = 0)
            ORDER BY d.Category, d.Name
        """), {'project_id': project_id, 'tenant_id': tenant_id}).fetchall()
    return jsonify([{
        'projectDocumentTypeId': r[0], 'projectId': r[1], 'documentTypeId': r[2],
        'isRequired': r[3], 'maxRevisions': r[4], 'workflowStep': r[5],
        'createdDateKey': r[6], 'modifiedDateKey': r[7],
        'code': r[8], 'name': r[9], 'category': r[10], 'nameLocal': r[11]
    } for r in rows])


@api_bp.route('/projects/<string:project_id>/document-types', methods=['POST'])
def add_project_document_type(project_id):
    data = request.get_json(silent=True) or {}
    type_id = data.get('documentTypeId')
    if not type_id:
        return jsonify({'error': 'documentTypeId is required'}), 400
    tenant_id, new_id, today = _tenant_id(), _new_id(), str(get_today_key())
    with get_engine().begin() as conn:
        project = conn.execute(text("""
            SELECT ProjectID FROM t_Project
            WHERE ProjectID = :pid AND (TenantID = :tenant_id OR :tenant_id = 0)
        """), {'pid': project_id, 'tenant_id': tenant_id}).fetchone()
        if not project:
            return jsonify({'error': 'Project not found for this tenant'}), 404
        doc_type = conn.execute(text("""
            SELECT DocumentTypeID FROM t_DocumentType
            WHERE DocumentTypeID = :did
              AND (TenantID = :tenant_id OR TenantID IS NULL OR :tenant_id = 0)
        """), {'did': type_id, 'tenant_id': tenant_id}).fetchone()
        if not doc_type:
            return jsonify({'error': 'Document type not found for this tenant'}), 404
        duplicate = conn.execute(text("""
            SELECT ProjectDocumentTypeID FROM t_ProjectDocumentType
            WHERE ProjectID = :pid AND DocumentTypeID = :did
        """), {'pid': project_id, 'did': type_id}).fetchone()
        if duplicate:
            return jsonify({'error': 'Document type already assigned to this project'}), 409
        conn.execute(text("""
            INSERT INTO t_ProjectDocumentType
            (ProjectDocumentTypeID, ProjectID, DocumentTypeID, IsRequired,
             MaxRevisions, WorkflowStep, CreatedDateKey, ModifiedDateKey)
            VALUES (:id, :pid, :did, :required, :max_revisions, :step, :today, :today)
        """), {
            'id': new_id, 'pid': project_id, 'did': type_id,
            'required': '1' if data.get('isRequired', True) else '0',
            'max_revisions': data.get('maxRevisions'),
            'step': data.get('workflowStep'), 'today': today
        })
    return jsonify({'success': True, 'projectDocumentTypeId': new_id}), 201


@api_bp.route('/projects/<string:project_id>/document-types/<string:assignment_id>',
              methods=['PUT', 'DELETE'])
def update_or_remove_project_document_type(project_id, assignment_id):
    tenant_id = _tenant_id()
    with get_engine().begin() as conn:
        exists = conn.execute(text("""
            SELECT x.ProjectDocumentTypeID FROM t_ProjectDocumentType x
            JOIN t_Project p ON p.ProjectID = x.ProjectID
            WHERE x.ProjectDocumentTypeID = :aid AND x.ProjectID = :pid
              AND (p.TenantID = :tenant_id OR :tenant_id = 0)
        """), {'aid': assignment_id, 'pid': project_id, 'tenant_id': tenant_id}).fetchone()
        if not exists:
            return jsonify({'error': 'Project document type not found for this tenant'}), 404
        if request.method == 'DELETE':
            conn.execute(text("""
                DELETE FROM t_ProjectDocumentType
                WHERE ProjectDocumentTypeID = :aid AND ProjectID = :pid
            """), {'aid': assignment_id, 'pid': project_id})
            return jsonify({'success': True})
        data = request.get_json(silent=True) or {}
        updates = {}
        if 'isRequired' in data:
            updates['IsRequired'] = '1' if data['isRequired'] else '0'
        if 'maxRevisions' in data:
            updates['MaxRevisions'] = data['maxRevisions']
        if 'workflowStep' in data:
            updates['WorkflowStep'] = data['workflowStep']
        if not updates:
            return jsonify({'error': 'No editable fields supplied'}), 400
        sets = ', '.join(f'{col} = :{col}' for col in updates)
        params = dict(updates, aid=assignment_id, pid=project_id, today=str(get_today_key()))
        conn.execute(text(f"""
            UPDATE t_ProjectDocumentType SET {sets}, ModifiedDateKey = :today
            WHERE ProjectDocumentTypeID = :aid AND ProjectID = :pid
        """), params)
    return jsonify({'success': True})