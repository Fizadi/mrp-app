# app/modules/manufacturing/api.py
print("🔄 Loading manufacturing API endpoints...")

from flask import request, jsonify, current_app, Response, session
from flask_login import login_required, current_user
from sqlalchemy.sql import text
from datetime import datetime, timedelta
import json
import csv
import io
import uuid
from app.services.bom_service import explode_bom, create_child_orders, get_order_hierarchy
from app.services.mrp_service import MRPEngine
from functools import wraps
from . import api_bp
from app.core.date_helpers import format_date as format_date_key
from app.modules.auth import verify_password  # noqa: F401 — Playbook G5 (uniform import)
import requests


def get_engine():
    return current_app.extensions['sqlalchemy'].engine


def _tenant_id():
    """Current tenant_id from session (defaults to 1). Tenant 0 = Super Admin (sees all)."""
    return session.get('tenant_id', 1)


def _parent_tenant(conn, table, id_col, id_value):
    """
    Look up the TenantID of a parent row so child INSERTs inherit the parent's tenant
    (never leak a Super Admin's tenant 0 into a specific tenant's data).
    Returns None if parent missing or column missing.
    """
    if not id_value:
        return None
    try:
        return conn.execute(
            text(f"SELECT TenantID FROM {table} WHERE {id_col} = :v"),
            {'v': id_value}
        ).scalar()
    except Exception as e:
        print(f"⚠️ _parent_tenant lookup failed for {table}.{id_col}={id_value}: {e}")
        return None


def _related_project_condition(project, params, project_col='ProjectID',
                               product_col='ProductId', company_project_col='CompanyProjectID'):
    """Build a tenant-safe 'related to selected project(s)' SQL condition."""
    if not project or str(project).strip() in ('', 'All'):
        return None

    proj_list = [p.strip() for p in str(project).split(',') if p.strip()]
    if not proj_list:
        return None

    placeholders = ', '.join([f':rp{i}' for i in range(len(proj_list))])
    for i, pid in enumerate(proj_list):
        params[f'rp{i}'] = pid

    return f"""(
        {project_col} IN (
            SELECT pr.ProjectID FROM t_Project pr
            WHERE pr.ProjectID IN ({placeholders})
              AND (pr.TenantID = :tenant_id OR :tenant_id = 0)
        )
        OR {product_col} IN (
            SELECT pp.ProductID FROM t_ProjectProducts pp
            WHERE pp.ProjectID IN ({placeholders})
              AND (pp.TenantID = :tenant_id OR :tenant_id = 0)
        )
        OR {company_project_col} IN (
            SELECT cp.CompanyProjectID FROM t_CompanyProject cp
            WHERE cp.CompanyProjectID IN ({placeholders})
              AND (cp.TenantID = :tenant_id OR :tenant_id = 0)
        )
    )"""


def date_to_key(date_str):
    """Convert YYYY-MM-DD to integer YYYYMMDD."""
    if not date_str:
        return None
    return int(date_str.replace('-', ''))


def get_today_key():
    """Get today's DateKey (YYYYMMDD as integer) for SQL Server."""
    try:
        engine = get_engine()
        with engine.connect() as conn:
            result = conn.execute(
                text("SELECT (YEAR(GETDATE()) * 10000 + MONTH(GETDATE()) * 100 + DAY(GETDATE())) AS TodayKey")
            ).scalar()
            return result
    except Exception as e:
        print(f"⚠️ Could not get today_key from SQL Server: {e}")
        return int(datetime.now().strftime('%Y%m%d'))


def get_today_datekey_sql():
    """
    Return the SQL expression for today's DateKey.
    Use this in queries where you need to compare with DateKey columns.
    """
    return "(YEAR(GETDATE()) * 10000 + MONTH(GETDATE()) * 100 + DAY(GETDATE()))"


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated:
            return jsonify({'error': 'Authentication required'}), 401
        engine = get_engine()
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT UserRoles FROM t_Users WHERE UserID = :uid"),
                {'uid': current_user.get_id()}
            ).fetchone()
            roles = json.loads(row[0]) if row and row[0] else []
            if 'ADMIN' not in roles:
                return jsonify({'error': 'Admin permission required'}), 403
        return f(*args, **kwargs)
    return decorated


# ============================================================================
# CURRENT USER ENDPOINT
# ============================================================================

@api_bp.route('/current-user', methods=['GET'])
def current_user_info():
    """Return current user info, or anonymous placeholder.
    Must NOT be wrapped in @login_required — base.html calls it on every page,
    and a 302 here cascades into a dashboard redirect (see handoff)."""
    from flask_login import current_user
    if not current_user.is_authenticated:
        return jsonify({
            'id': None,
            'name': 'Guest',
            'username': '',
            'email': '',
            'fullname': 'Guest',
            'language_code': 'en',
            'authenticated': False,
        })
    return jsonify({
        'id': current_user.id,
        'name': current_user.fullname,
        'username': current_user.username,
        'email': current_user.email,
        'fullname': current_user.fullname,
        'language_code': getattr(current_user, 'language_code', 'en'),
        'authenticated': True,
        'tenant_id': session.get('tenant_id', 1),
        'is_super_admin': session.get('tenant_id', 1) == 0,
    })

# ============================================================================
# PROJECTS LIST ENDPOINT
# ============================================================================

@api_bp.route('/projects/list', methods=['GET'])
@login_required
def projects_list():
    """List all projects for dropdown (tenant-scoped)."""
    tenant_id = _tenant_id()
    lang = session.get('lang', 'en')

    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT ProjectID, ProjectName, ProjectNameLocal
                FROM t_Project
                WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                ORDER BY ProjectName
            """),
            {'tenant_id': tenant_id}
        ).fetchall()

    projects = []
    for r in rows:
        name = r[1]
        if lang != 'en' and r[2] and str(r[2]).strip():
            name = r[2]

        projects.append({
            'ProjectID': r[0],
            'ProjectName': name,
            'ProjectNameEnglish': r[1],
            'ProjectNameLocal': r[2]
        })

    return jsonify(projects)


# ============================================================================
# WORKFLOW MODULE API HELPER
# ============================================================================

def call_workflow_api(endpoint, method='GET', data=None):
    """Helper to call Workflow module API."""
    try:
        from app.services.workflow_service import WorkflowService

        print(f"📡 call_workflow_api: endpoint={endpoint}, method={method}, data={data}")

        if 'status' in endpoint and method.upper() == 'GET':
            parts = endpoint.split('/')
            parts = [p for p in parts if p]

            if len(parts) >= 3:
                entity_type = parts[1]
                entity_id = parts[2]
            else:
                entity_type = data.get('entity_type') if data else None
                entity_id = data.get('entity_id') if data else None

            if entity_type and entity_id:
                result = WorkflowService.get_workflow_status(entity_type, entity_id)
                if result is not None:
                    return result, None
                return None, 'not_found'
            return None, 'Invalid request format'

        elif 'check' in endpoint and method.upper() == 'GET':
            parts = endpoint.split('/')
            parts = [p for p in parts if p]

            if len(parts) >= 3:
                entity_type = parts[1]
                entity_id = parts[2]
            else:
                entity_type = data.get('entity_type') if data else None
                entity_id = data.get('entity_id') if data else None

            if entity_type and entity_id:
                result = WorkflowService.check_workflow_complete(entity_type, entity_id)
                return result, None
            return None, 'Invalid request format'

        else:
            return None, f'Unsupported endpoint: {endpoint}'

    except ImportError as e:
        current_app.logger.error(f"Could not import WorkflowService: {e}")
        import traceback
        traceback.print_exc()
        return None, f'Workflow service not available: {str(e)}'
    except Exception as e:
        current_app.logger.error(f"Workflow API call error: {str(e)}")
        import traceback
        traceback.print_exc()
        return None, f'Workflow API call failed: {str(e)}'


# ============================================================================
# JOB ORDER DETAIL & SHOP FLOOR DASHBOARD API ENDPOINTS
# ============================================================================

def get_order_workflow_status(order_id, engine):
    """Get workflow status for this order - SQL Server compatible."""
    try:
        with engine.connect() as conn:
            order = conn.execute(
                text("SELECT WorkflowID FROM t_ProductionOrder WHERE ProductionOrderId = :oid"),
                {'oid': order_id}
            ).first()

            if not order or not order[0]:
                return {
                    'hasWorkflow': False,
                    'status': 'NotStarted',
                    'message': 'No workflow associated with this order'
                }

            workflow_id = order[0]

            workflow = conn.execute(
                text("""
                    SELECT TOP 1
                        w.WorkflowID,
                        w.Status,
                        w.CurrentStep,
                        wf.WorkflowName,
                        wf.Steps,
                        w.CreatedDateKey,
                        w.StartedDateKey,
                        w.CompletedDateKey,
                        w.AssignedTo,
                        u.FullName as AssignedToName,
                        w.DueDateKey
                    FROM t_Workflow w
                    JOIN t_WorkflowDefinitions wf ON w.WorkflowTemplateID = wf.WorkflowID
                    LEFT JOIN t_Users u ON w.AssignedTo = u.UserID
                    WHERE w.WorkflowID = :wfid
                """),
                {'wfid': workflow_id}
            ).first()

            if not workflow:
                return {
                    'hasWorkflow': False,
                    'status': 'NotStarted',
                    'message': 'Workflow not found'
                }

            try:
                current_step = int(workflow[2] or 0)
            except (ValueError, TypeError):
                current_step = 0

            steps = json.loads(workflow[4]) if workflow[4] else []

            current_step_name = 'Complete'
            if steps and current_step > 0:
                step_index = current_step - 1
                if step_index < len(steps):
                    current_step_name = steps[step_index].get('name', f'Step {current_step}')

            created_date_key = workflow[5]
            started_date_key = workflow[6]
            completed_date_key = workflow[7]
            due_date_key = workflow[10]

            return {
                'hasWorkflow': True,
                'workflowId': workflow[0],
                'status': workflow[1] or 'Pending',
                'currentStep': current_step,
                'workflowName': workflow[3],
                'steps': steps,
                'currentStepName': current_step_name,
                'currentStepRole': steps[current_step - 1]['role'] if steps and current_step > 0 and current_step <= len(steps) else None,
                'createdDateKey': created_date_key,
                'createdDateFormatted': format_date_key(created_date_key) if created_date_key else '',
                'startedDateKey': started_date_key,
                'startedDateFormatted': format_date_key(started_date_key) if started_date_key else '',
                'completedDateKey': completed_date_key,
                'completedDateFormatted': format_date_key(completed_date_key) if completed_date_key else '',
                'assignedTo': workflow[8],
                'assignedToName': workflow[9],
                'dueDateKey': due_date_key,
                'dueDateFormatted': format_date_key(due_date_key) if due_date_key else '',
                'isComplete': workflow[1] == 'Completed'
            }

    except Exception as e:
        print(f"❌ Error getting workflow status: {e}")
        import traceback
        traceback.print_exc()
        return {
            'hasWorkflow': False,
            'status': 'Error',
            'message': str(e)
        }


@api_bp.route('/orders/<string:order_id>/detail')
@login_required
def get_job_order_detail(order_id):
    """
    Get comprehensive job order detail for the dashboard.
    Includes header info, routing, components, quality, serials, and workflow.
    """
    print(f"🔍 get_job_order_detail called for order: {order_id}")

    engine = get_engine()
    tenant_id = _tenant_id()

    with engine.connect() as conn:
        order = conn.execute(
            text("""
                SELECT 
                    po.ProductionOrderId,
                    po.ProductId,
                    p.descEnglish as ProductName,
                    p.descFarsi as ProductNameFarsi,
                    po.OrderType,
                    po.OrderQuantity,
                    po.Status,
                    po.Priority,
                    po.StartDateKey,
                    po.EndDateKey,
                    po.ScheduleStartDateKey,
                    po.ScheduleEndDateKey,
                    po.ActualStartDateKey,
                    po.ActualEndDateKey,
                    po.ProjectID,
                    pr.ProjectName,
                    po.OrderSource,
                    po.SalesOrderID,
                    po.CustomerReference,
                    po.EngineeringVersion,
                    po.BOMVersion,
                    po.RoutingVersion,
                    po.EstimatedTotalCost,
                    po.ActualTotalCost,
                    po.CostVariance,
                    po.HoldReason,
                    po.BlockedReason,
                    po.QualityStatus,
                    po.WorkflowStatus,
                    po.CurrentRoutingStep,
                    po.NextRoutingStep,
                    po.TenantID
                FROM t_ProductionOrder po
                LEFT JOIN t_Product p ON po.ProductId = p.ProductId
                LEFT JOIN t_Project pr ON po.ProjectID = pr.ProjectID
                WHERE po.ProductionOrderId = :oid
                  AND (po.TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()

        if not order:
            return jsonify({'error': 'Order not found'}), 404

        lang = session.get('lang', 'en')
        product_name = order[2]
        if lang != 'en' and order[3] and str(order[3]).strip():
            product_name = order[3]

        routing = get_order_routing(order_id, order[1], engine)
        components = get_order_components(order_id, order[1], engine)
        quality = get_order_quality(order_id, order[1], engine)
        serials = get_order_serials(order_id, engine)
        workflow = get_order_workflow_status(order_id, engine)
        stats = calculate_order_stats(order, routing, components, serials, quality)

        start_date_key = order[8]
        end_date_key = order[9]
        schedule_start_key = order[10]
        schedule_end_key = order[11]
        actual_start_key = order[12]
        actual_end_key = order[13]

        return jsonify({
            'order': {
                'id': order[0],
                'productId': order[1],
                'productName': product_name,
                'orderType': order[4],
                'quantity': order[5],
                'status': order[6],
                'priority': order[7],
                'startDateKey': start_date_key,
                'startDateFormatted': format_date_key(start_date_key) if start_date_key else '',
                'endDateKey': end_date_key,
                'endDateFormatted': format_date_key(end_date_key) if end_date_key else '',
                'scheduleStartDateKey': schedule_start_key,
                'scheduleStartDateFormatted': format_date_key(schedule_start_key) if schedule_start_key else '',
                'scheduleEndDateKey': schedule_end_key,
                'scheduleEndDateFormatted': format_date_key(schedule_end_key) if schedule_end_key else '',
                'actualStartDateKey': actual_start_key,
                'actualStartDateFormatted': format_date_key(actual_start_key) if actual_start_key else '',
                'actualEndDateKey': actual_end_key,
                'actualEndDateFormatted': format_date_key(actual_end_key) if actual_end_key else '',
                'projectId': order[14],
                'projectName': order[15],
                'orderSource': order[16],
                'salesOrderId': order[17],
                'customerReference': order[18],
                'engineeringVersion': order[19] or 1,
                'bomVersion': order[20] or 1,
                'routingVersion': order[21] or 1,
                'estimatedTotalCost': float(order[22] or 0),
                'actualTotalCost': float(order[23] or 0),
                'costVariance': float(order[24] or 0),
                'holdReason': order[25],
                'blockedReason': order[26],
                'qualityStatus': order[27] or 'Pending',
                'workflowStatus': order[28] or 'NotStarted',
                'currentRoutingStep': order[29],
                'nextRoutingStep': order[30],
                'tenantId': order[31],
            },
            'routing': routing,
            'components': components,
            'quality': quality,
            'serials': serials,
            'workflow': workflow,
            'stats': stats
        })


def get_order_routing(order_id, product_id, engine):
    """Get routing with actual vs planned times."""
    today_sql = get_today_datekey_sql()

    with engine.connect() as conn:
        rows = conn.execute(
            text(f"""
                SELECT 
                    CAST(r.OperationSequence AS INT) as OperationSequence,
                    r.WorkCenterID,
                    wc.Name as WorkCenterName,
                    wc.Type as WorkCenterType,
                    CAST(r.SetupTimeHours AS DECIMAL(18,4)) as PlannedSetup,
                    CAST(r.RunTimeHoursPerUnit AS DECIMAL(18,4)) as PlannedRun,
                    CAST((CAST(r.SetupTimeHours AS DECIMAL(18,4)) + (CAST(r.RunTimeHoursPerUnit AS DECIMAL(18,4)) * :qty)) AS DECIMAL(18,4)) as PlannedTotal,
                    CAST(pd.SetupTimeHours AS DECIMAL(18,4)) as ActualSetup,
                    CAST(pd.RunTimeHours AS DECIMAL(18,4)) as ActualRun,
                    pd.ActualStart,
                    pd.ActualEnd,
                    pd.Status as StepStatus,
                    pd.BatchId,
                    pd.MachineID,
                    m.MachineCode,
                    m.MachineName
                FROM t_WorkCenterRouting r
                JOIN t_WorkCenter wc ON r.WorkCenterID = wc.WorkCenterID
                LEFT JOIN t_ProductionOrderDetail pd ON pd.ProductionOrderId = :oid 
                    AND pd.OperationSequence = r.OperationSequence
                LEFT JOIN t_Machine m ON pd.MachineID = m.MachineID
                WHERE r.ProductID = :pid
                  AND (r.ObsoleteDateKey IS NULL OR r.ObsoleteDateKey > {today_sql})
                ORDER BY CAST(r.OperationSequence AS INT)
            """),
            {'oid': order_id, 'pid': product_id, 'qty': 1}
        ).fetchall()

    routing = []
    for r in rows:
        planned_total = float(r[6] or 0)
        actual_setup = float(r[7] or 0)
        actual_run = float(r[8] or 0)
        actual_total = actual_setup + actual_run

        status = r[11] or 'Pending'
        is_completed = status == 'Completed'
        is_in_progress = status == 'InProgress'

        routing.append({
            'sequence': int(r[0]) if r[0] else 0,
            'workCenterId': r[1],
            'workCenterName': r[2] or r[1],
            'workCenterType': r[3] or 'Internal',
            'plannedSetup': float(r[4] or 0),
            'plannedRun': float(r[5] or 0),
            'plannedTotal': planned_total,
            'actualSetup': actual_setup,
            'actualRun': actual_run,
            'actualTotal': actual_total,
            'varianceSetup': actual_setup - float(r[4] or 0),
            'varianceRun': actual_run - float(r[5] or 0),
            'varianceTotal': actual_total - planned_total,
            'actualStart': r[9],
            'actualEnd': r[10],
            'status': status,
            'isCompleted': is_completed,
            'isInProgress': is_in_progress,
            'isPending': not is_completed and not is_in_progress,
            'batchId': r[12],
            'machineId': r[13],
            'machineCode': r[14],
            'machineName': r[15]
        })

    return routing


def get_order_components(order_id, product_id, engine):
    """Get BOM components with their current stages."""
    today_sql = get_today_datekey_sql()

    with engine.connect() as conn:
        rows = conn.execute(
            text(f"""
                SELECT 
                    b.ComponentProductID,
                    p.descEnglish as ComponentName,
                    p.descFarsi as ComponentNameFarsi,
                    CAST(b.Quantity AS DECIMAL(18,4)) as RequiredQuantity,
                    CAST(b.BOMLevel AS INT) as BOMLevel,
                    CAST(b.OperationSequence AS INT) as OperationSequence,
                    CAST(COALESCE(pc.IssuedQuantity, 0) AS DECIMAL(18,4)) as IssuedQuantity,
                    CAST(COALESCE(ioh.Qty, 0) AS DECIMAL(18,4)) as AvailableQuantity
                FROM t_BOM b
                JOIN t_Product p ON b.ComponentProductID = p.ProductId
                LEFT JOIN t_ProductionOrderComponents pc ON pc.ComponentProductID = b.ComponentProductID 
                    AND pc.ProductionOrderId = :oid
                LEFT JOIN t_InventoryOnHand ioh ON b.ComponentProductID = ioh.ProductID
                WHERE b.ParentProductID = :pid
                  AND (b.ObsoleteDateKey IS NULL OR CAST(b.ObsoleteDateKey AS INT) > {today_sql})
                  AND (b.Status = 'Active' OR b.Status IS NULL)
                ORDER BY CAST(b.BOMLevel AS INT), CAST(b.OperationSequence AS INT)
            """),
            {'oid': order_id, 'pid': product_id}
        ).fetchall()

    lang = session.get('lang', 'en')
    components = []
    for r in rows:
        comp_name = r[1]
        if lang != 'en' and r[2] and str(r[2]).strip():
            comp_name = r[2]

        required = float(r[3] or 0)
        issued = float(r[6] or 0)
        available = float(r[7] or 0)
        shortage = max(0, required - available)

        if issued >= required:
            status = 'Fully Issued'
        elif issued > 0:
            status = 'Partially Issued'
        else:
            status = 'Pending'

        if issued >= required:
            stage = 'Complete'
        elif issued > 0:
            stage = 'In Progress'
        else:
            stage = 'Not Started'

        components.append({
            'componentId': r[0],
            'componentName': comp_name,
            'requiredQuantity': required,
            'bomLevel': int(r[4] or 1),
            'operationSequence': int(r[5] or 0),
            'issuedQuantity': issued,
            'stage': stage,
            'status': status,
            'shortageQuantity': shortage,
            'availableQuantity': available,
            'currentWorkCenter': 'STOCK',
            'isShortage': shortage > 0,
            'isFullyIssued': issued >= required,
            'isPartiallyIssued': 0 < issued < required
        })

    return components


def get_order_quality(order_id, product_id, engine):
    """Get quality operations and their results for this order."""
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT 
                    qoa.AssignmentID,
                    qoa.QCOperationID,
                    qom.Name as OperationName,
                    qom.Category,
                    qoa.IsRequired,
                    qoa.IsCritical,
                    qoa.SamplingSize,
                    qoa.SamplingFrequency,
                    qoa.SpecMin,
                    qoa.SpecTarget,
                    qoa.SpecMax,
                    qoa.MeasurementUnit,
                    qoa.WorkCenterID,
                    wc.Name as WorkCenterName,
                    qoa.OperationSequence,
                    ib.BatchNumber,
                    ib.Status as BatchStatus,
                    ib.OverallResult as BatchResult,
                    ib.InspectionDateKey,
                    ir.ResultID,
                    ir.PassFail,
                    ir.MeasuredValue,
                    ir.InspectedBy,
                    ir.InspectedDateKey,
                    ir.InspectorNotes,
                    u.FullName as InspectorName
                FROM t_QualityOperationAssignment qoa
                JOIN t_QualityOperationMaster qom ON qoa.QCOperationID = qom.DefinitionID
                LEFT JOIN t_WorkCenter wc ON qoa.WorkCenterID = wc.WorkCenterID
                LEFT JOIN t_QualityInspectionBatch ib ON ib.ProductID = :pid 
                    AND ib.SourceID = :oid
                LEFT JOIN t_QualityInspectionResult ir ON ir.BatchID = ib.BatchID 
                    AND ir.QCOperationID = qoa.QCOperationID
                LEFT JOIN t_Users u ON ir.InspectedBy = u.UserID
                WHERE qoa.SourceType = 'Product'
                  AND qoa.SourceID = :pid
                  AND qoa.IsActive = '1'
                ORDER BY CAST(qoa.OperationSequence AS INT)
            """),
            {'oid': order_id, 'pid': product_id}
        ).fetchall()

    quality_ops = []
    for r in rows:
        inspection_date_key = r[18]
        inspected_date_key = r[23]

        quality_ops.append({
            'assignmentId': r[0],
            'qcOperationId': r[1],
            'operationName': r[2],
            'description': '',
            'category': r[3] or 'General',
            'isRequired': str(r[4]) == '1' if r[4] is not None else False,
            'isCritical': str(r[5]) == '1' if r[5] is not None else False,
            'samplingSize': r[6] or 1,
            'samplingFrequency': r[7] or 'Each',
            'specMin': float(r[8]) if r[8] is not None else None,
            'specTarget': float(r[9]) if r[9] is not None else None,
            'specMax': float(r[10]) if r[10] is not None else None,
            'measurementUnit': r[11],
            'workCenterId': r[12],
            'workCenterName': r[13] or r[12],
            'operationSequence': r[14] or 0,
            'batchNumber': r[15],
            'batchStatus': r[16] or 'Pending',
            'batchResult': r[17],
            'inspectionDateKey': inspection_date_key,
            'inspectionDateFormatted': format_date_key(int(inspection_date_key)) if inspection_date_key else '',
            'resultId': r[19],
            'passFail': r[20],
            'measuredValue': float(r[21]) if r[21] is not None else None,
            'inspectedBy': r[22],
            'inspectedDateKey': inspected_date_key,
            'inspectedDateFormatted': format_date_key(int(inspected_date_key)) if inspected_date_key else '',
            'comment': r[24],
            'inspectorName': r[25] or r[22]
        })

    return quality_ops


def get_order_serials(order_id, engine):
    """Get serial numbers for this order."""
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT 
                    SerialNumber,
                    ProductID,
                    Status,
                    InspectionResult,
                    CurrentLocation,
                    ProductionDateKey,
                    WarrantyEndDateKey
                FROM t_SerialNumbers
                WHERE ProductionOrderID = :oid
                ORDER BY SerialNumber
            """),
            {'oid': order_id}
        ).fetchall()

    serials = []
    for r in rows:
        production_date_key = r[5]
        warranty_end_date_key = r[6]

        serials.append({
            'serialNumber': r[0],
            'productId': r[1],
            'status': r[2] or 'InProduction',
            'inspectionResult': r[3] or 'Pending',
            'currentLocation': r[4] or 'Not Scanned',
            'workCenterId': None,
            'workCenterName': 'Unknown',
            'productionDateKey': production_date_key,
            'productionDateFormatted': format_date_key(int(production_date_key)) if production_date_key else '',
            'warrantyEndDateKey': warranty_end_date_key,
            'warrantyEndDateFormatted': format_date_key(int(warranty_end_date_key)) if warranty_end_date_key else ''
        })

    return serials


def calculate_order_stats(order, routing, components, serials, quality):
    """Calculate summary statistics for the dashboard."""
    total_steps = len(routing)
    completed_steps = sum(1 for r in routing if r['isCompleted'])
    in_progress_steps = sum(1 for r in routing if r['isInProgress'])
    pending_steps = total_steps - completed_steps - in_progress_steps

    planned_total = sum(r['plannedTotal'] for r in routing)
    actual_total = sum(r['actualTotal'] for r in routing)

    total_components = len(components)
    issued_components = sum(1 for c in components if c['isFullyIssued'])
    partially_issued = sum(1 for c in components if c['isPartiallyIssued'])

    total_quality_ops = len(quality)
    passed_ops = sum(1 for q in quality if str(q.get('passFail')) == '1')
    failed_ops = sum(1 for q in quality if str(q.get('passFail')) == '0')
    pending_ops = total_quality_ops - passed_ops - failed_ops

    total_serials = len(serials)
    completed_serials = sum(1 for s in serials if s['status'] in ['Completed', 'InStock', 'Shipped'])

    return {
        'routing': {
            'totalSteps': total_steps,
            'completedSteps': completed_steps,
            'inProgressSteps': in_progress_steps,
            'pendingSteps': pending_steps,
            'progressPercent': round((completed_steps / total_steps * 100) if total_steps > 0 else 0, 1),
            'plannedTotalHours': round(planned_total, 2),
            'actualTotalHours': round(actual_total, 2),
            'varianceHours': round(actual_total - planned_total, 2)
        },
        'components': {
            'totalComponents': total_components,
            'fullyIssued': issued_components,
            'partiallyIssued': partially_issued,
            'notIssued': total_components - issued_components - partially_issued,
            'hasShortage': any(c['isShortage'] for c in components),
            'shortageCount': sum(1 for c in components if c['isShortage'])
        },
        'quality': {
            'totalOperations': total_quality_ops,
            'passed': passed_ops,
            'failed': failed_ops,
            'pending': pending_ops
        },
        'serials': {
            'total': total_serials,
            'completed': completed_serials,
            'inProgress': total_serials - completed_serials,
            'progressPercent': round((completed_serials / total_serials * 100) if total_serials > 0 else 0, 1)
        },
        'order': {
            'plannedQuantity': order[5] or 0,
            'estimatedCost': float(order[22] or 0),
            'actualCost': float(order[23] or 0),
            'costVariance': float(order[24] or 0)
        }
    }


# ============================================================================
# JOB ORDER DETAIL - ROUTING ACTION ENDPOINTS
# ============================================================================

@api_bp.route('/orders/<string:order_id>/routing/<int:sequence>/start', methods=['POST'])
@login_required
def start_routing_step(order_id, sequence):
    """Start a routing operation."""
    data = request.get_json()
    machine_id = data.get('machineId')
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.begin() as conn:
        order = conn.execute(
            text("SELECT Status FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()
        if not order:
            return jsonify({'error': 'Order not found'}), 404

        if order[0] not in ['Released', 'InProgress']:
            return jsonify({'error': f'Cannot start operation in {order[0]} status'}), 400

        existing = conn.execute(
            text("""
                SELECT 1 FROM t_ProductionOrderDetail 
                WHERE ProductionOrderId = :oid AND OperationSequence = :seq
            """),
            {'oid': order_id, 'seq': sequence}
        ).first()

        if existing:
            status = conn.execute(
                text("""
                    SELECT Status FROM t_ProductionOrderDetail 
                    WHERE ProductionOrderId = :oid AND OperationSequence = :seq
                """),
                {'oid': order_id, 'seq': sequence}
            ).scalar()
            if status == 'Completed':
                return jsonify({'error': 'Operation already completed'}), 400
            if status == 'InProgress':
                return jsonify({'error': 'Operation already in progress'}), 400

            conn.execute(
                text("""
                    UPDATE t_ProductionOrderDetail
                    SET Status = 'InProgress', 
                        ActualStart = :now,
                        MachineID = :machine_id
                    WHERE ProductionOrderId = :oid AND OperationSequence = :seq
                """),
                {'oid': order_id, 'seq': sequence, 'machine_id': machine_id,
                 'now': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
            )
        else:
            conn.execute(
                text("""
                    INSERT INTO t_ProductionOrderDetail
                    (ProductionOrderId, OperationSequence, Status, ActualStart, MachineID)
                    VALUES (:oid, :seq, 'InProgress', :now, :machine_id)
                """),
                {'oid': order_id, 'seq': sequence, 'machine_id': machine_id,
                 'now': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
            )

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET CurrentRoutingStep = :seq
                WHERE ProductionOrderId = :oid
            """),
            {'seq': sequence, 'oid': order_id}
        )

    return jsonify({
        'message': f'Operation {sequence} started successfully',
        'status': 'InProgress'
    })


@api_bp.route('/orders/<string:order_id>/routing/<int:sequence>/complete', methods=['POST'])
@login_required
def complete_routing_step(order_id, sequence):
    """Complete a routing operation."""
    data = request.get_json()
    actual_setup = data.get('actualSetup', 0)
    actual_run = data.get('actualRun', 0)
    actual_quantity = data.get('actualQuantity')
    yield_loss = data.get('yieldLoss', 0)
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.begin() as conn:
        order = conn.execute(
            text("SELECT Status FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()
        if not order:
            return jsonify({'error': 'Order not found'}), 404

        detail = conn.execute(
            text("""
                SELECT Status FROM t_ProductionOrderDetail 
                WHERE ProductionOrderId = :oid AND OperationSequence = :seq
            """),
            {'oid': order_id, 'seq': sequence}
        ).first()

        if not detail:
            return jsonify({'error': 'Operation not started'}), 400

        if detail[0] != 'InProgress':
            return jsonify({'error': f'Operation is {detail[0]}, cannot complete'}), 400

        conn.execute(
            text("""
                UPDATE t_ProductionOrderDetail
                SET Status = 'Completed',
                    ActualEnd = :now,
                    SetupTimeHours = :setup,
                    RunTimeHours = :run,
                    ActualQuantity = COALESCE(:qty, ActualQuantity),
                    YieldLoss = :yield
                WHERE ProductionOrderId = :oid AND OperationSequence = :seq
            """),
            {
                'oid': order_id,
                'seq': sequence,
                'setup': actual_setup,
                'run': actual_run,
                'qty': actual_quantity,
                'yield': yield_loss,
                'now': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            }
        )

        next_step = conn.execute(
            text("""
                SELECT TOP 1 OperationSequence 
                FROM t_WorkCenterRouting 
                WHERE ProductID = (SELECT ProductId FROM t_ProductionOrder WHERE ProductionOrderId = :oid)
                  AND OperationSequence > :seq
                ORDER BY CAST(OperationSequence AS INT)
            """),
            {'oid': order_id, 'seq': sequence}
        ).scalar()

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET CurrentRoutingStep = COALESCE(:next, CurrentRoutingStep),
                    NextRoutingStep = (
                        SELECT TOP 1 OperationSequence 
                        FROM t_WorkCenterRouting 
                        WHERE ProductID = (SELECT ProductId FROM t_ProductionOrder WHERE ProductionOrderId = :oid)
                          AND OperationSequence > COALESCE(:next, :seq)
                        ORDER BY CAST(OperationSequence AS INT)
                    )
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id, 'seq': sequence, 'next': next_step}
        )

        if next_step is None:
            all_completed = conn.execute(
                text("""
                    SELECT CASE WHEN EXISTS (
                        SELECT 1 FROM t_ProductionOrderDetail
                        WHERE ProductionOrderId = :oid AND Status != 'Completed'
                    ) THEN 0 ELSE 1 END
                """),
                {'oid': order_id}
            ).scalar()

            if all_completed:
                conn.execute(
                    text("""
                        UPDATE t_ProductionOrder
                        SET Status = 'Completed',
                            ActualEndDateKey = (YEAR(GETDATE()) * 10000 + MONTH(GETDATE()) * 100 + DAY(GETDATE()))
                        WHERE ProductionOrderId = :oid
                          AND Status = 'InProgress'
                    """),
                    {'oid': order_id}
                )

    return jsonify({
        'message': f'Operation {sequence} completed successfully',
        'nextStep': next_step,
        'allComplete': next_step is None
    })


# ============================================================================
# JOB ORDER DETAIL - QUALITY ACTION ENDPOINTS
# ============================================================================

@api_bp.route('/orders/<string:order_id>/quality/<string:assignment_id>/record', methods=['POST'])
@login_required
def record_quality_result(order_id, assignment_id):
    """Record a quality inspection result."""
    data = request.get_json()
    pass_fail = data.get('passFail')
    measured_value = data.get('measuredValue')
    comment = data.get('comment', '')
    today_key = int(datetime.now().strftime('%Y%m%d'))
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.begin() as conn:
        parent = conn.execute(
            text("SELECT TenantID FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()
        if not parent:
            return jsonify({'error': 'Order not found'}), 404
        # Child inherits parent's TenantID
        parent_tenant = parent[0] if parent[0] is not None else tenant_id

        assignment = conn.execute(
            text("""
                SELECT QCOperationID, SourceID, IsCritical
                FROM t_QualityOperationAssignment
                WHERE AssignmentID = :aid
            """),
            {'aid': assignment_id}
        ).first()

        if not assignment:
            return jsonify({'error': 'Quality operation not found'}), 404

        batch = conn.execute(
            text("""
                SELECT TOP 1 BatchID FROM t_QualityInspectionBatch
                WHERE SourceID = :oid AND ProductID = :pid
                  AND Status IN ('Pending', 'InProgress')
                ORDER BY BatchID DESC
            """),
            {'oid': order_id, 'pid': assignment[1]}
        ).first()

        if not batch:
            batch_id = str(uuid.uuid4()).upper()
            batch_number = f"BATCH-{order_id}-{today_key}"
            conn.execute(
                text("""
                    INSERT INTO t_QualityInspectionBatch
                    (BatchID, BatchNumber, ProductID, SourceType, SourceID, Status, InspectionDateKey, TenantID)
                    VALUES (:bid, :bn, :pid, 'ProductionOrder', :oid, 'InProgress', :date, :tenant_id)
                """),
                {'bid': batch_id, 'bn': batch_number, 'pid': assignment[1],
                 'oid': order_id, 'date': str(today_key), 'tenant_id': parent_tenant}
            )
        else:
            batch_id = batch[0]

        result_id = str(uuid.uuid4()).upper()
        conn.execute(
            text("""
                INSERT INTO t_QualityInspectionResult
                (ResultID, BatchID, QCOperationID, PassFail, MeasuredValue, 
                 InspectedBy, InspectedDateKey, InspectorNotes)
                VALUES (:rid, :bid, :qcid, :pf, :mv, :inspector, :date, :comment)
            """),
            {
                'rid': result_id,
                'bid': batch_id,
                'qcid': assignment[0],
                'pf': pass_fail,
                'mv': measured_value,
                'inspector': current_user.get_id(),
                'date': str(today_key),
                'comment': comment
            }
        )

        if str(assignment[2]) == '1' and str(pass_fail) == '0':
            conn.execute(
                text("""
                    UPDATE t_ProductionOrder
                    SET Status = 'Blocked',
                        BlockedReason = 'Critical quality failure on operation ' + CAST(:qcid AS NVARCHAR(50))
                    WHERE ProductionOrderId = :oid
                """),
                {'oid': order_id, 'qcid': assignment[0]}
            )

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET QualityStatus = CASE 
                    WHEN EXISTS (
                        SELECT 1 FROM t_QualityInspectionResult 
                        WHERE BatchID = :bid AND PassFail = '0'
                    ) THEN 'Failed'
                    WHEN EXISTS (
                        SELECT 1 FROM t_QualityInspectionResult 
                        WHERE BatchID = :bid AND PassFail = '1'
                    ) THEN 'Passed'
                    ELSE 'Pending'
                END
                WHERE ProductionOrderId = :oid
            """),
            {'bid': batch_id, 'oid': order_id}
        )

    return jsonify({
        'message': 'Quality result recorded',
        'passFail': pass_fail,
        'batchId': batch_id,
        'resultId': result_id
    })


@api_bp.route('/orders/<string:order_id>/components/<string:component_id>/stage', methods=['PUT'])
@login_required
def update_component_stage(order_id, component_id):
    """Update the stage of a BOM component — requires schema migration to enable."""
    return jsonify({
        'error': 'Component stage tracking is not enabled. '
                 'Requires migration on t_ProductionOrderComponents '
                 '(Stage, CurrentWorkCenterID, UpdatedDate).'
    }), 501


# ============================================================================
# JOB ORDER (general)
# ============================================================================

@api_bp.route('/orders/<string:order_id>')
@login_required
def get_job_order(order_id):
    """Get full order detail including BOM, routing, quality, costing, documents."""
    engine = get_engine()
    tenant_id = _tenant_id()

    with engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT po.ProductionOrderId, po.ProductId, po.OrderType, po.OrderQuantity,
                       po.EndDateKey, po.ProjectID, po.Priority, po.Status,
                       po.StartDateKey, po.CreatedBy, po.ReleasedDateKey, po.ActualEndDateKey,
                       COALESCE(po.SalesOrderID, '') as SalesOrderID,
                       COALESCE(po.CustomerReference, '') as CustomerReference,
                       COALESCE(po.EngineeringVersion, 1) as EngineeringVersion,
                       COALESCE(po.BOMVersion, 1) as BOMVersion,
                       COALESCE(po.RoutingVersion, 1) as RoutingVersion,
                       po.ScheduleStartDateKey, po.ScheduleEndDateKey, po.ActualStartDateKey,
                       po.EstimatedMaterialCost, po.EstimatedLaborCost, po.EstimatedOverheadCost,
                       po.EstimatedTotalCost, po.ActualMaterialCost, po.ActualLaborCost,
                       po.ActualOverheadCost, po.ActualTotalCost, po.CostVariance,
                       po.HoldReason, po.BlockedReason,
                       po.WorkflowID, po.WorkflowStatus, po.NextWorkflowStep,
                       p.descEnglish as ProductName,
                       COALESCE(po.QualityStatus, 'Pending') as QualityStatus
                FROM t_ProductionOrder po
                LEFT JOIN t_Product p ON po.ProductId = p.ProductId
                WHERE po.ProductionOrderId = :oid
                  AND (po.TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()

        if not row:
            return jsonify({'error': 'Order not found'}), 404

        components = conn.execute(
            text("""
                SELECT ComponentProductID, 
                       CAST(RequiredQuantity AS DECIMAL(18,4)) as RequiredQuantity, 
                       CAST(COALESCE(IssuedQuantity, 0) AS DECIMAL(18,4)) as IssuedQuantity
                FROM t_ProductionOrderComponents
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id}
        ).fetchall()

        components_list = []
        for c in components:
            avail = conn.execute(
                text("SELECT CAST(COALESCE(SUM(CAST(Qty AS DECIMAL(18,4))), 0) AS DECIMAL(18,4)) FROM t_InventoryOnHand WHERE ProductID = :pid"),
                {'pid': c[0]}
            ).scalar() or 0

            shortage = max(0, float(c[1]) - float(avail))
            status = 'Shortage' if shortage > 0 else 'Available'

            components_list.append({
                'componentId': c[0],
                'required': float(c[1]),
                'issued': float(c[2] or 0),
                'available': float(avail),
                'shortage': float(shortage),
                'status': status,
                'description': ''
            })

        product_id = row[1]
        operations = []
        if product_id:
            ops = conn.execute(
                text("""
                    SELECT OperationSequence, 
                           WorkCenterID, 
                           CAST(SetupTimeHours AS DECIMAL(18,4)) as SetupTimeHours, 
                           CAST(RunTimeHoursPerUnit AS DECIMAL(18,4)) as RunTimeHoursPerUnit
                    FROM t_WorkCenterRouting
                    WHERE ProductID = :pid
                      AND (ObsoleteDateKey IS NULL OR ObsoleteDateKey > (YEAR(GETDATE()) * 10000 + MONTH(GETDATE()) * 100 + DAY(GETDATE())))
                    ORDER BY CAST(OperationSequence AS INT)
                """),
                {'pid': product_id}
            ).fetchall()

            for op in ops:
                operations.append({
                    'sequence': int(op[0]) if op[0] else 0,
                    'workCenter': op[1],
                    'workCenterName': op[1],
                    'setupTime': float(op[2] or 0),
                    'runTime': float(op[3] or 0),
                    'totalTime': float((op[2] or 0) + (op[3] or 0))
                })

        documents = conn.execute(
            text("""
                SELECT DocumentType, Description, IsMandatory, UploadedDateKey
                FROM t_JobOrderDocument
                WHERE ProductionOrderID = :oid
            """),
            {'oid': order_id}
        ).fetchall()

        documents_list = []
        for d in documents:
            uploaded_date_key = d[3]
            try:
                dk_int = int(uploaded_date_key) if uploaded_date_key else None
            except (TypeError, ValueError):
                dk_int = None
            documents_list.append({
                'documentType': d[0],
                'description': d[1],
                'isMandatory': str(d[2]) == '1' if d[2] is not None else False,
                'uploadedDateKey': dk_int,
                'uploadedDateFormatted': format_date_key(dk_int) if dk_int else ''
            })

        due_date_key = row[4]
        start_date_key = row[8]
        released_date_key = row[10]
        actual_end_date_key = row[11]
        schedule_start_key = row[17]
        schedule_end_key = row[18]
        actual_start_key = row[19]

        response_data = {
            'id': row[0],
            'productId': row[1],
            'productName': row[33] or row[1],
            'orderType': row[2],
            'quantity': float(row[3] or 0),
            'dueDateKey': due_date_key,
            'dueDateFormatted': format_date_key(due_date_key) if due_date_key else '',
            'projectId': row[5],
            'priority': int(row[6] or 2),
            'status': row[7],
            'startDateKey': start_date_key,
            'startDateFormatted': format_date_key(start_date_key) if start_date_key else '',
            'createdBy': row[9],
            'releasedDateKey': released_date_key,
            'releasedDateFormatted': format_date_key(released_date_key) if released_date_key else '',
            'actualEndDateKey': actual_end_date_key,
            'actualEndDateFormatted': format_date_key(actual_end_date_key) if actual_end_date_key else '',
            'salesOrderId': row[12],
            'customerReference': row[13],
            'engineeringVersion': int(row[14] or 1),
            'bomVersion': int(row[15] or 1),
            'routingVersion': int(row[16] or 1),
            'scheduleStartDateKey': schedule_start_key,
            'scheduleStartDateFormatted': format_date_key(schedule_start_key) if schedule_start_key else '',
            'scheduleEndDateKey': schedule_end_key,
            'scheduleEndDateFormatted': format_date_key(schedule_end_key) if schedule_end_key else '',
            'actualStartDateKey': actual_start_key,
            'actualStartDateFormatted': format_date_key(actual_start_key) if actual_start_key else '',
            'estimatedMaterialCost': float(row[20] or 0),
            'estimatedLaborCost': float(row[21] or 0),
            'estimatedOverheadCost': float(row[22] or 0),
            'estimatedTotalCost': float(row[23] or 0),
            'actualMaterialCost': float(row[24] or 0),
            'actualLaborCost': float(row[25] or 0),
            'actualOverheadCost': float(row[26] or 0),
            'actualTotalCost': float(row[27] or 0),
            'costVariance': float(row[28] or 0),
            'holdReason': row[29],
            'blockedReason': row[30],
            'components': components_list,
            'operations': operations,
            'qualityStatus': row[34] or 'Pending',
            'documents': documents_list,
            'workflowId': row[31],
            'workflowStatus': row[32] or 'NotStarted',
            'nextWorkflowStep': row[33]
        }

        return jsonify(response_data)


# ============================================================================
# JOB ORDERS API ENDPOINTS
# ============================================================================

@api_bp.route('/orders/stats', methods=['GET'])
@login_required
def job_orders_stats():
    """KPI counts for job orders."""
    status = request.args.get('status')
    product = request.args.get('product_id')
    project = request.args.get('project_id') or session.get('current_project_id', 'All')
    date_from = request.args.get('date_from')
    date_to = request.args.get('date_to')

    tenant_id = _tenant_id()

    engine = get_engine()
    params = {'tenant_id': tenant_id}

    conditions = ["(TenantID = :tenant_id OR :tenant_id = 0)"]

    if status:
        conditions.append("Status = :status")
        params['status'] = status
    if product:
        conditions.append("ProductId = :product")
        params['product'] = product
    related_condition = _related_project_condition(project, params)
    if related_condition:
        conditions.append(related_condition)
    if date_from:
        conditions.append("EndDateKey >= :from_key")
        params['from_key'] = date_to_key(date_from)
    if date_to:
        conditions.append("EndDateKey <= :to_key")
        params['to_key'] = date_to_key(date_to)

    where_clause = " AND ".join(conditions)
    sql = f"""
        SELECT Status, COUNT(*) as cnt
        FROM t_ProductionOrder
        WHERE {where_clause}
        GROUP BY Status
    """
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()

    counts = {row[0]: row[1] for row in rows}
    return jsonify({
        'Draft': counts.get('Draft', 0),
        'Released': counts.get('Released', 0),
        'InProgress': counts.get('InProgress', 0),
        'Completed': counts.get('Completed', 0),
        'Closed': counts.get('Closed', 0),
        'Hold': counts.get('Hold', 0),
        'Blocked': counts.get('Blocked', 0),
        'Canceled': counts.get('Canceled', 0)
    })


@api_bp.route('/orders', methods=['GET'])
@login_required
def list_job_orders():
    """List job orders with filters and workflow status (tenant-scoped)."""
    import json
    import traceback
    try:
        from flask import session, request, jsonify
        from sqlalchemy import text

        from app.core.date_helpers import get_engine, date_to_key, format_date

        tenant_id = _tenant_id()
        status    = request.args.get('status')
        product   = request.args.get('product_id')
        project   = request.args.get('project_id') or session.get('current_project_id', 'All')
        date_from = request.args.get('date_from')
        date_to   = request.args.get('date_to')

        args = []

        conditions = ["(po.TenantID = :tenant_id OR :tenant_id = 0)"]
        params_dict = {'tenant_id': tenant_id}

        if status:
            conditions.append("po.Status = :status")
            params_dict['status'] = status
        if product:
            conditions.append("po.ProductId = :product")
            params_dict['product'] = product

        related_condition = _related_project_condition(
            project, params_dict,
            project_col='po.ProjectID',
            product_col='po.ProductId',
            company_project_col='po.CompanyProjectID'
        )
        if related_condition:
            conditions.append(related_condition)

        if date_from:
            conditions.append("po.EndDateKey >= :from_key")
            params_dict['from_key'] = date_to_key(date_from)
        if date_to:
            conditions.append("po.EndDateKey <= :to_key")
            params_dict['to_key'] = date_to_key(date_to)

        where_clause = " AND ".join(conditions)

        sql = f"""
            SELECT
                po.ProductionOrderId, po.ProductId,
                p.descEnglish AS ProductName, p.descFarsi AS ProductNameFarsi,
                po.OrderType, po.OrderQuantity, po.Status, po.EndDateKey,
                po.ProjectID, pr.ProjectName, pr.ProjectNameLocal,
                po.OrderSource, po.SalesOrderID, po.CustomerReference,
                po.EngineeringVersion, po.CompanyProjectID,
                po.EstimatedTotalCost, po.ActualTotalCost,
                po.WorkflowID, po.WorkflowStatus
            FROM t_ProductionOrder po
            LEFT JOIN t_Product p  ON po.ProductId  = p.ProductId
            LEFT JOIN t_Project pr ON po.ProjectID  = pr.ProjectID
            WHERE {where_clause}
            ORDER BY po.StartDateKey DESC
        """

        engine = get_engine()

        with engine.connect() as conn:
            rows = conn.execute(text(sql), params_dict).fetchall()

        workflow_ids = list({r._mapping.get('WorkflowID') for r in rows
                             if r._mapping.get('WorkflowID')})
        workflow_map = {}
        if workflow_ids:
            wf_ph = ', '.join([f':w{i}' for i in range(len(workflow_ids))])
            wf_params = {f'w{i}': wfid for i, wfid in enumerate(workflow_ids)}
            wf_sql = f"""
                SELECT w.WorkflowID, w.CurrentStep, w.Status,
                       wf.Steps, wf.WorkflowCode
                FROM t_Workflow w
                LEFT JOIN t_WorkflowDefinitions wf
                       ON w.WorkflowTemplateID = wf.WorkflowID
                WHERE w.WorkflowID IN ({wf_ph})
            """
            with engine.connect() as conn2:
                for wfr in conn2.execute(text(wf_sql), wf_params):
                    workflow_map[wfr[0]] = {
                        'current_step':  wfr[1],
                        'status':        wfr[2],
                        'steps_json':    wfr[3],
                        'workflow_code': wfr[4],
                    }

        lang = session.get('lang', 'en')

        def _f(v):
            try: return float(v or 0)
            except (TypeError, ValueError): return 0.0
        def _i(v, d=1):
            try: return int(v or d)
            except (TypeError, ValueError): return d

        orders = []
        for r in rows:
            rd = dict(r._mapping)

            due_date_key = rd.get('EndDateKey')
            try:
                formatted_due_date = format_date(due_date_key) if due_date_key else ''
            except Exception:
                try:
                    dk = int(due_date_key) if due_date_key else 0
                    formatted_due_date = (
                        f"{dk//10000:04d}-{(dk//100)%100:02d}-{dk%100:02d}" if dk else ''
                    )
                except Exception:
                    formatted_due_date = ''

            product_name = rd.get('ProductName') or ''
            if lang != 'en' and (rd.get('ProductNameFarsi') or '').strip():
                product_name = rd.get('ProductNameFarsi')

            project_name = rd.get('ProjectName') or ''
            if lang != 'en' and (rd.get('ProjectNameLocal') or '').strip():
                project_name = rd.get('ProjectNameLocal')

            workflow_id     = rd.get('WorkflowID')
            workflow_status = rd.get('WorkflowStatus') or 'NotStarted'
            workflow_step_display = 'Not Started'
            workflow_code = None

            if workflow_id and workflow_id in workflow_map:
                wf = workflow_map[workflow_id]
                wf_status    = wf['status'] or 'Pending'
                steps_json   = wf['steps_json']
                workflow_code= wf.get('workflow_code')
                current_step = _i(wf['current_step'], 1)

                if wf_status == 'Completed':
                    workflow_step_display = 'Complete'
                elif wf_status == 'Rejected':
                    workflow_step_display = 'Rejected'
                else:
                    step_name = ''
                    if steps_json:
                        try:
                            steps = json.loads(steps_json) if isinstance(steps_json, str) else steps_json
                            if isinstance(steps, list):
                                for step in steps:
                                    if step.get('step') == current_step:
                                        step_name = step.get('name', ''); break
                        except Exception as e:
                            print("[job_orders] steps parse:", e)
                    workflow_step_display = (
                        f"Step {current_step}: {step_name}" if step_name
                        else f"Step {current_step}"
                    )

            orders.append({
                'id':                 rd.get('ProductionOrderId'),
                'productId':          rd.get('ProductId'),
                'productName':        product_name,
                'orderType':          rd.get('OrderType') or 'Manufacturing',
                'quantity':           _f(rd.get('OrderQuantity')),
                'status':             rd.get('Status') or 'Draft',
                'dueDateKey':         due_date_key,
                'dueDateFormatted':   formatted_due_date,
                'projectId':          rd.get('ProjectID'),
                'projectName':        project_name,
                'orderSource':        rd.get('OrderSource') or 'Manual',
                'salesOrderId':       rd.get('SalesOrderID'),
                'customerReference':  rd.get('CustomerReference'),
                'engineeringVersion': _i(rd.get('EngineeringVersion'), 1),
                'companyProjectId':   rd.get('CompanyProjectID'),
                'estimatedCost':      _f(rd.get('EstimatedTotalCost')),
                'actualCost':         _f(rd.get('ActualTotalCost')),
                'ecoWarning':         False,
                'completedQuantity':  0,
                'workflowId':         workflow_id,
                'workflowStatus':     workflow_status,
                'workflowStepDisplay':workflow_step_display,
                'workflowState':      workflow_status,
                'workflowCode':       workflow_code,
            })

        return jsonify(orders)

    except Exception as e:
        traceback.print_exc()
        return jsonify({'error': str(e), 'trace': traceback.format_exc()}), 500


@api_bp.route('/orders', methods=['POST'])
@login_required
def create_job_order():
    """Create a new job order with full BOM explosion and child order creation."""
    data = request.get_json()
    product_id = data.get('productId')
    quantity = data.get('quantity')
    due_date = data.get('dueDate')
    order_type = data.get('orderType', 'Manufacturing')
    project_id = data.get('projectId')
    priority = data.get('priority', 2)
    sales_order_id = data.get('salesOrderId')
    customer_id = data.get('customerId')
    customer_reference = data.get('customerReference')
    schedule_start = data.get('scheduleStart')
    schedule_end = data.get('scheduleEnd')
    order_source = data.get('orderSource', 'Manual')
    company_project_id = data.get('companyProjectId')

    if not quantity or quantity <= 0:
        return jsonify({'error': 'Valid quantity is required'}), 400

    tenant_id = _tenant_id()
    today_key = int(datetime.now().strftime('%Y%m%d'))
    due_key = date_to_key(due_date) if due_date else None
    sched_start_key = date_to_key(schedule_start) if schedule_start else None
    sched_end_key = date_to_key(schedule_end) if schedule_end else None

    engine = get_engine()
    created_child_orders = []

    should_explode = data.get('explodeBOM', True)

    print(f"🚀 Creating job order for product: {product_id}, quantity: {quantity}, tenant: {tenant_id}")
    print(f"🔧 should_explode: {should_explode}")

    with engine.begin() as conn:
        if product_id:
            product_ok = conn.execute(text("""
                SELECT 1 FROM t_Product
                WHERE ProductId = :pid AND (TenantID = :tid OR :tid = 0)
            """), {'pid': product_id, 'tid': tenant_id}).first()
            if not product_ok:
                return jsonify({'error': 'Product not found for tenant'}), 403

        if project_id and str(project_id).strip() and project_id != 'All':
            project_ok = conn.execute(text("""
                SELECT 1 FROM t_Project
                WHERE ProjectID = :pid AND (TenantID = :tid OR :tid = 0)
            """), {'pid': project_id, 'tid': tenant_id}).first()
            if not project_ok:
                project_ok = conn.execute(text("""
                    SELECT 1 FROM t_CompanyProject
                    WHERE CompanyProjectID = :pid AND (TenantID = :tid OR :tid = 0)
                """), {'pid': project_id, 'tid': tenant_id}).first()
            if not project_ok:
                return jsonify({'error': 'Project not found for tenant'}), 403

        if company_project_id and str(company_project_id).strip():
            company_project_ok = conn.execute(text("""
                SELECT 1 FROM t_Project
                WHERE ProjectID = :pid AND (TenantID = :tid OR :tid = 0)
            """), {'pid': company_project_id, 'tid': tenant_id}).first()
            if not company_project_ok:
                company_project_ok = conn.execute(text("""
                    SELECT 1 FROM t_CompanyProject
                    WHERE CompanyProjectID = :pid AND (TenantID = :tid OR :tid = 0)
                """), {'pid': company_project_id, 'tid': tenant_id}).first()
            if not company_project_ok:
                return jsonify({'error': 'Company project not found for tenant'}), 403

        res = conn.execute(text(
            "SELECT MAX(CAST(SUBSTRING(ProductionOrderId, 4, LEN(ProductionOrderId) - 3) AS INT)) "
            "FROM t_ProductionOrder WHERE ProductionOrderId LIKE 'PO-[0-9]%'"
        ))
        max_num = res.scalar() or 0
        next_num = max_num + 1
        order_id = f"PO-{next_num:05d}"
        print(f"📋 Generated order ID: {order_id}")

        bom_ver = 1
        routing_ver = 1
        eng_ver = 1
        est_mat_cost = 0
        est_lab_cost = 0
        est_oh_cost = 0
        est_total = 0

        if product_id:
            bom_ver = conn.execute(
                text("SELECT COUNT(*) FROM t_BOM WHERE ParentProductID = :pid"),
                {'pid': product_id}
            ).scalar() or 1

            routing_ver = conn.execute(
                text("SELECT COUNT(*) FROM t_WorkCenterRouting WHERE ProductID = :pid"),
                {'pid': product_id}
            ).scalar() or 1

            mat_cost = conn.execute(
                text("""
                    SELECT SUM(CAST(b.Quantity AS DECIMAL(18,4)) * CAST(COALESCE(p.StandardCost, 0) AS DECIMAL(18,4)))
                    FROM t_BOM b
                    JOIN t_Product p ON b.ComponentProductID = p.ProductId
                    WHERE b.ParentProductID = :pid
                      AND (b.IsActive = '1' OR b.IsActive IS NULL)
                      AND (b.EffectiveDateKey IS NULL OR CAST(b.EffectiveDateKey AS INT) <= :today)
                """),
                {'pid': product_id, 'today': today_key}
            ).scalar() or 0
            est_mat_cost = float(mat_cost) * float(quantity)

            labor_cost = conn.execute(
                text("""
                    SELECT SUM(
                        (CAST(wcr.SetupTimeHours AS DECIMAL(18,4)) +
                         (CAST(wcr.RunTimeHoursPerUnit AS DECIMAL(18,4)) * :qty))
                        * CAST(COALESCE(wc.HourlyRate, 0) AS DECIMAL(18,4))
                    )
                    FROM t_WorkCenterRouting wcr
                    LEFT JOIN t_WorkCenter wc ON wcr.WorkCenterID = wc.WorkCenterID
                    WHERE wcr.ProductID = :pid
                      AND (wcr.ObsoleteDateKey IS NULL OR wcr.ObsoleteDateKey > :today)
                """),
                {'pid': product_id, 'qty': quantity, 'today': today_key}
            ).scalar() or 0

            est_lab_cost = float(labor_cost)
            est_oh_cost = est_lab_cost * 0.15
            est_total = est_mat_cost + est_lab_cost + est_oh_cost

        conn.execute(
            text("""
                INSERT INTO t_ProductionOrder
                (ProductionOrderId, ProductId, OrderType, OrderQuantity, Status,
                 StartDateKey, EndDateKey, Priority, ProjectID, CreatedBy, OrderSource,
                 SalesOrderID, CustomerReference, EngineeringVersion, BOMVersion,
                 RoutingVersion, ScheduleStartDateKey, ScheduleEndDateKey,
                 EstimatedMaterialCost, EstimatedLaborCost, EstimatedOverheadCost,
                 EstimatedTotalCost, CompanyProjectID, TenantID,
                 WorkflowStatus, OrderCategory, SourcingType, ChildOrderCount)
                VALUES (:oid, :pid, :otype, :qty, 'Draft',
                        :start, :due, :prio, :proj, :user, :source,
                        :soid, :cref, :engv, :bomv, :routev,
                        :sched_start, :sched_end, :mat_cost, :lab_cost, :oh_cost,
                        :total_est, :company_proj, :tenant_id,
                        'NotStarted', 'Assembly', 'Make', 0)
            """),
            {'oid': order_id, 'pid': product_id, 'otype': order_type, 'qty': quantity,
             'start': today_key, 'due': due_key, 'prio': priority, 'proj': project_id,
             'user': current_user.get_id(), 'source': order_source,
             'soid': sales_order_id, 'cref': customer_reference,
             'engv': eng_ver, 'bomv': bom_ver, 'routev': routing_ver,
             'sched_start': sched_start_key, 'sched_end': sched_end_key,
             'mat_cost': est_mat_cost, 'lab_cost': est_lab_cost,
             'oh_cost': est_oh_cost, 'total_est': est_total,
             'company_proj': company_project_id, 'tenant_id': tenant_id}
        )

        conn.execute(
            text("""
                INSERT INTO t_ProductionOrderDetail
                (ProductionOrderId, OperationSequence, Status, BatchId)
                VALUES (:oid, 0, 'Planned', :batch)
            """),
            {'oid': order_id, 'batch': f"BATCH-{order_id}"}
        )

        if product_id and should_explode:
            try:
                from app.services.bom_service import explode_bom, create_child_orders

                print(f"🔨 Exploding BOM for product: {product_id}, quantity: {quantity}")

                components = explode_bom(product_id, quantity)

                print(f"📋 Found {len(components)} components")

                if components:
                    parent_order_data = {
                        'tenant_id': tenant_id,
                        'created_by': current_user.get_id(),
                        'parent_order_id': order_id
                    }

                    created_child_orders = create_child_orders(
                        order_id,
                        components,
                        parent_order_data,
                        conn
                    )

                    print(f"✅ Created {len(created_child_orders)} child orders")

                    if created_child_orders:
                        conn.execute(
                            text("""
                                UPDATE t_ProductionOrder 
                                SET ChildOrderCount = :count 
                                WHERE ProductionOrderId = :oid
                            """),
                            {'count': len(created_child_orders), 'oid': order_id}
                        )

                    all_components = []
                    def flatten_components(comp_list, level=0):
                        for comp in comp_list:
                            all_components.append({
                                'product_id': comp['product_id'],
                                'quantity': comp['quantity'],
                                'sourcing_type': comp.get('sourcing_type')
                            })
                            if comp.get('children'):
                                flatten_components(comp['children'], level + 1)

                    flatten_components(components)

                    print(f"📋 Total components to insert: {len(all_components)}")

                    for comp in all_components:
                        scrap = conn.execute(
                            text("""
                                SELECT CAST(ScrapFactor AS DECIMAL(18,4)) FROM t_BOM 
                                WHERE ParentProductID = :pid AND ComponentProductID = :cid
                                  AND (IsActive = '1' OR IsActive IS NULL)
                            """),
                            {'pid': product_id, 'cid': comp['product_id']}
                        ).scalar() or 0

                        req_qty = float(comp['quantity']) * (1 + float(scrap or 0) / 100.0)

                        # Inherit tenant from parent (do NOT use _tenant_id() directly,
                        # otherwise Super Admin could create orphan data)
                        parent_tenant = _parent_tenant(conn, 't_ProductionOrder',
                                                       'ProductionOrderId', order_id)
                        if parent_tenant is None:
                            parent_tenant = tenant_id

                        conn.execute(
                            text("""
                                INSERT INTO t_ProductionOrderComponents
                                (ComponentID, ProductionOrderId, ComponentProductID, RequiredQuantity, IssuedQuantity, TenantID)
                                VALUES (:cid_pk, :oid, :cid, :req, '0', :tenant_id)
                            """),
                            {
                                'cid_pk': str(uuid.uuid4()).upper(),
                                'oid': order_id,
                                'cid': comp['product_id'],
                                'req': req_qty,
                                'tenant_id': parent_tenant
                            }
                        )
                else:
                    print(f"⚠️ No BOM components found for product: {product_id}")
            except Exception as e:
                print(f"❌ BOM explosion failed: {str(e)}")
                import traceback
                traceback.print_exc()
        else:
            print(f"⏭️ Skipping BOM explosion (product_id: {product_id}, should_explode: {should_explode})")

    workflow_triggered = False
    workflow_id = None
    workflow_message = None

    try:
        workflow_data = {
            'entity_type': 'ProductionOrder',
            'entity_id': order_id,
            'tenant_id': tenant_id,
            'trigger_event': 'Draft',
            'created_by': current_user.get_id(),
            'additional_data': {
                'project_id': project_id or company_project_id,
                'product_id': product_id,
                'customer_id': customer_id,
                'sales_order_id': sales_order_id
            }
        }

        print(f"⏳ Triggering workflow for order: {order_id}")
        wf_response, wf_error = call_workflow_api('/trigger', 'POST', workflow_data)

        if wf_error and wf_error != 'not_found':
            workflow_message = f"Workflow trigger failed: {wf_error}"
            print(f"❌ Workflow trigger failed: {wf_error}")
        elif wf_response and wf_response.get('success'):
            workflow_triggered = True
            workflow_id = wf_response.get('workflow_id')
            workflow_message = wf_response.get('message', 'Workflow triggered successfully')
            print(f"✅ Workflow triggered: {workflow_id}")

            with engine.begin() as conn:
                conn.execute(
                    text("""
                        UPDATE t_ProductionOrder
                        SET WorkflowID = :wfid, WorkflowStatus = 'Pending'
                        WHERE ProductionOrderId = :oid
                    """),
                    {'wfid': workflow_id, 'oid': order_id}
                )

                if created_child_orders:
                    for child in created_child_orders:
                        if child.get('type') == 'Manufacturing':
                            print(f"⏳ Creating workflow for child order: {child['order_id']}")
                            child_wf_data = {
                                'entity_type': 'ProductionOrder',
                                'entity_id': child['order_id'],
                                'tenant_id': tenant_id,
                                'trigger_event': 'Draft',
                                'created_by': current_user.get_id()
                            }
                            child_wf_response, child_wf_error = call_workflow_api('/trigger', 'POST', child_wf_data)
                            if child_wf_response and child_wf_response.get('success'):
                                conn.execute(
                                    text("""
                                        UPDATE t_ProductionOrder
                                        SET WorkflowID = :wfid, WorkflowStatus = 'Pending'
                                        WHERE ProductionOrderId = :oid
                                    """),
                                    {'wfid': child_wf_response.get('workflow_id'), 'oid': child['order_id']}
                                )
                                print(f"✅ Child workflow created: {child_wf_response.get('workflow_id')}")
        else:
            workflow_message = "Workflow trigger returned unknown response"
            print(f"⚠️ Unknown workflow response: {wf_response}")

    except Exception as e:
        workflow_message = f"Workflow trigger exception: {str(e)}"
        print(f"❌ Workflow trigger exception: {str(e)}")
        import traceback
        traceback.print_exc()

    response_data = {
        'message': 'Job order created',
        'orderId': order_id,
        'dueDateKey': due_key,
        'dueDateFormatted': format_date_key(due_key) if due_key else '',
        'childOrders': created_child_orders if created_child_orders else [],
        'childOrderCount': len(created_child_orders) if created_child_orders else 0,
        'workflow': {
            'triggered': workflow_triggered,
            'workflow_id': workflow_id,
            'message': workflow_message
        }
    }

    print(f"📦 Response: {response_data}")
    return jsonify(response_data), 201


@api_bp.route('/orders/<string:order_id>', methods=['PUT'])
@login_required
def update_job_order(order_id):
    """Update a job order (only Draft allowed)."""
    data = request.get_json()
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.begin() as conn:
        cur_status = conn.execute(
            text("SELECT Status FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).scalar()
        if cur_status is None:
            return jsonify({'error': 'Order not found'}), 404
        if cur_status != 'Draft':
            return jsonify({'error': 'Only Draft orders can be edited'}), 400

        updates = []
        params = {'oid': order_id}
        if 'quantity' in data:
            updates.append("OrderQuantity = :qty")
            params['qty'] = data['quantity']
        if 'dueDate' in data:
            due_key = date_to_key(data['dueDate'])
            updates.append("EndDateKey = :due")
            params['due'] = due_key
        if 'scheduleStart' in data:
            sched_start_key = date_to_key(data['scheduleStart'])
            updates.append("ScheduleStartDateKey = :sched_start")
            params['sched_start'] = sched_start_key
        if 'scheduleEnd' in data:
            sched_end_key = date_to_key(data['scheduleEnd'])
            updates.append("ScheduleEndDateKey = :sched_end")
            params['sched_end'] = sched_end_key
        if 'projectId' in data:
            updates.append("ProjectID = :proj")
            params['proj'] = data['projectId']
        if 'priority' in data:
            updates.append("Priority = :prio")
            params['prio'] = data['priority']
        if 'orderType' in data:
            updates.append("OrderType = :otype")
            params['otype'] = data['orderType']
        if 'salesOrderId' in data:
            updates.append("SalesOrderID = :soid")
            params['soid'] = data['salesOrderId']
        if 'customerReference' in data:
            updates.append("CustomerReference = :cref")
            params['cref'] = data['customerReference']
        if updates:
            sql = f"UPDATE t_ProductionOrder SET {', '.join(updates)} WHERE ProductionOrderId = :oid"
            conn.execute(text(sql), params)
        else:
            return jsonify({'error': 'No fields to update'}), 400

    return jsonify({'message': 'Job order updated'}), 200


# ============================================================================
# ORDER ACTION ENDPOINTS
# ============================================================================

@api_bp.route('/orders/<string:order_id>/release', methods=['POST'])
@login_required
def release_job_order(order_id):
    """Release a job order with workflow validation."""
    try:
        today_key = int(datetime.now().strftime('%Y%m%d'))
        tenant_id = _tenant_id()
        engine = get_engine()

        workflow_response, error = call_workflow_api(f'/check/ProductionOrder/{order_id}', 'GET')

        if error and error != 'not_found':
            current_app.logger.error(f"Workflow check failed: {error}")
            return jsonify({'error': f'Workflow check failed: {error}'}), 503

        if workflow_response and not workflow_response.get('complete', False):
            current_step = workflow_response.get('current_step_name', 'Unknown')
            return jsonify({
                'error': 'Cannot release order until workflow is complete',
                'current_step': current_step
            }), 400

        with engine.begin() as conn:
            order = conn.execute(
                text("SELECT Status FROM t_ProductionOrder "
                     "WHERE ProductionOrderId = :oid "
                     "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
                {'oid': order_id, 'tenant_id': tenant_id}
            ).first()

            if not order:
                return jsonify({'error': 'Order not found'}), 404
            if order[0] != 'Draft':
                return jsonify({'error': f'Cannot release order in {order[0]} status'}), 400

            conn.execute(
                text("""
                    UPDATE t_ProductionOrder
                    SET Status = 'Released', ReleasedDateKey = :rel
                    WHERE ProductionOrderId = :oid
                """),
                {'rel': today_key, 'oid': order_id}
            )

        return jsonify({
            'message': 'Order released successfully',
            'releasedDateKey': today_key,
            'releasedDateFormatted': format_date_key(today_key)
        }), 200

    except Exception as e:
        current_app.logger.error(f"Release error: {str(e)}")
        return jsonify({'error': str(e)}), 500


@api_bp.route('/orders/<string:order_id>/start', methods=['POST'])
@login_required
def start_job_order(order_id):
    """Start production (Released → InProgress)."""
    today_key = int(datetime.now().strftime('%Y%m%d'))
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'InProgress', ActualStartDateKey = :today
                WHERE ProductionOrderId = :oid AND Status = 'Released'
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'today': today_key, 'oid': order_id, 'tenant_id': tenant_id}
        )
    return jsonify({
        'message': 'Order started',
        'actualStartDateKey': today_key,
        'actualStartDateFormatted': format_date_key(today_key)
    })


@api_bp.route('/orders/<string:order_id>/hold', methods=['POST'])
@login_required
def hold_job_order(order_id):
    """Put order on hold."""
    data = request.get_json()
    reason = data.get('reason', '')
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'Hold', HoldReason = :reason
                WHERE ProductionOrderId = :oid
                  AND Status IN ('Released', 'InProgress')
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'reason': reason, 'oid': order_id, 'tenant_id': tenant_id}
        )
    return jsonify({'message': 'Order placed on hold'})


@api_bp.route('/orders/<string:order_id>/resume', methods=['POST'])
@login_required
def resume_job_order(order_id):
    """Resume a held order."""
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'InProgress', HoldReason = NULL
                WHERE ProductionOrderId = :oid AND Status = 'Hold'
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'oid': order_id, 'tenant_id': tenant_id}
        )
    return jsonify({'message': 'Order resumed'})


@api_bp.route('/orders/<string:order_id>/components', methods=['GET'])
@login_required
def get_order_components_endpoint(order_id):
    """Get components for an order (for issue materials modal)."""
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.connect() as conn:
        parent = conn.execute(
            text("SELECT 1 FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()
        if not parent:
            return jsonify({'error': 'Order not found'}), 404

        rows = conn.execute(
            text("""
                SELECT ComponentProductID, RequiredQuantity, IssuedQuantity
                FROM t_ProductionOrderComponents
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id}
        ).fetchall()

    components = []
    for r in rows:
        components.append({
            'componentId': r[0],
            'requiredQuantity': float(r[1] or 0),
            'issuedQuantity': float(r[2] or 0)
        })
    return jsonify(components)


@api_bp.route('/orders/<string:order_id>/issue', methods=['POST'])
@login_required
def issue_materials(order_id):
    """Issue materials for an order."""
    data = request.get_json()
    items = data.get('items', [])
    tenant_id = _tenant_id()

    if not items:
        return jsonify({'error': 'No items to issue'}), 400

    engine = get_engine()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    today_str = str(int(datetime.now().strftime('%Y%m%d')))

    with engine.begin() as conn:
        parent = conn.execute(
            text("SELECT TenantID FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()
        if not parent:
            return jsonify({'error': 'Order not found'}), 404
        parent_tenant = parent[0] if parent[0] is not None else tenant_id

        for item in items:
            comp_id = item.get('componentProductId')
            qty = item.get('issuedQuantity', 0)

            if not qty or float(qty) <= 0:
                continue

            conn.execute(
                text("""
                    UPDATE t_ProductionOrderComponents
                    SET IssuedQuantity = CAST(CAST(COALESCE(CAST(IssuedQuantity AS DECIMAL(18,4)), 0) + :qty AS DECIMAL(18,4)) AS NVARCHAR(50))
                    WHERE ProductionOrderId = :oid AND ComponentProductID = :cid
                """),
                {'qty': qty, 'oid': order_id, 'cid': comp_id}
            )

            conn.execute(
                text("""
                    UPDATE t_InventoryOnHand
                    SET Qty = Qty - :qty
                    WHERE ProductID = :pid
                      AND (TenantID = :tenant_id OR :tenant_id = 0)
                """),
                {'qty': qty, 'pid': comp_id, 'tenant_id': parent_tenant}
            )

            conn.execute(
                text("""
                    INSERT INTO t_InventoryTransactions
                    (TransactionID, ProductID, TransactionType, Qty, ReferenceID,
                     TransactionDateKey, CreatedBy, CreatedAt, TenantID)
                    VALUES (:txid, :pid, 'ISSUE', :qty, :ref, :date, :user, :now, :tenant_id)
                """),
                {
                    'txid': str(uuid.uuid4()).upper(),
                    'pid': comp_id,
                    'qty': str(-float(qty)),
                    'ref': f"Order {order_id}",
                    'date': today_str,
                    'user': current_user.get_id(),
                    'now': now_str,
                    'tenant_id': parent_tenant
                }
            )

    return jsonify({'message': 'Materials issued successfully'})


@api_bp.route('/orders/<string:order_id>/quantity', methods=['POST'])
@login_required
def report_quantity(order_id):
    """Report completed quantity."""
    data = request.get_json()
    completed_qty = data.get('completedQuantity', 0)
    scrap_qty = data.get('scrapQuantity', 0)
    generate_serials = data.get('generateSerials', False)
    serial_prefix = data.get('serialPrefix', '')

    today_key = int(datetime.now().strftime('%Y%m%d'))
    tenant_id = _tenant_id()
    engine = get_engine()

    with engine.begin() as conn:
        order = conn.execute(
            text("""
                SELECT OrderQuantity, ProductId, Status, TenantID
                FROM t_ProductionOrder
                WHERE ProductionOrderId = :oid
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()

        if not order:
            return jsonify({'error': 'Order not found'}), 404

        parent_tenant = order[3] if order[3] is not None else tenant_id

        if order[2] not in ['Released', 'InProgress']:
            return jsonify({'error': f'Cannot report quantity for order in {order[2]} status'}), 400

        conn.execute(
            text("""
                UPDATE t_ProductionOrderDetail
                SET ActualQuantity = COALESCE(ActualQuantity, 0) + :cq,
                    YieldLoss = COALESCE(YieldLoss, 0) + :scrap
                WHERE ProductionOrderId = :oid
            """),
            {'cq': completed_qty, 'scrap': scrap_qty, 'oid': order_id}
        )

        current_total = conn.execute(
            text("SELECT COALESCE(SUM(ActualQuantity), 0) FROM t_ProductionOrderDetail WHERE ProductionOrderId = :oid"),
            {'oid': order_id}
        ).scalar() or 0

        if float(current_total) >= float(order[0] or 0):
            new_status = 'Completed'
            conn.execute(
                text("""
                    UPDATE t_ProductionOrder
                    SET Status = 'Completed', ActualEndDateKey = :today
                    WHERE ProductionOrderId = :oid
                """),
                {'today': today_key, 'oid': order_id}
            )
        else:
            new_status = 'InProgress'

        if generate_serials and order[1]:
            prefix = serial_prefix or f"{order[1]}-"
            for i in range(int(completed_qty)):
                serial_number = f"{prefix}{today_key}-{i+1:04d}"
                conn.execute(
                    text("""
                        INSERT INTO t_SerialNumbers
                        (SerialNumberID, ProductID, SerialNumber, ProductionOrderID,
                         ProductionDateKey, Status, TenantID)
                        VALUES (:sid, :pid, :sn, :oid, :date, 'Produced', :tenant_id)
                    """),
                    {
                        'sid': str(uuid.uuid4()).upper(),
                        'pid': order[1],
                        'sn': serial_number,
                        'oid': order_id,
                        'date': str(today_key),
                        'tenant_id': parent_tenant
                    }
                )

        if order[1]:
            conn.execute(
                text("""
                    UPDATE t_InventoryOnHand
                    SET Qty = Qty + :qty
                    WHERE ProductID = :pid AND WarehouseID = 'MAIN'
                      AND (TenantID = :tenant_id OR :tenant_id = 0)
                """),
                {'qty': completed_qty, 'pid': order[1], 'tenant_id': parent_tenant}
            )

    return jsonify({
        'message': 'Quantity reported',
        'status': new_status,
        'completedTotal': float(current_total),
        'plannedTotal': float(order[0] or 0)
    })


@api_bp.route('/orders/<string:order_id>/complete', methods=['POST'])
@login_required
def complete_job_order(order_id):
    """Complete the order."""
    today_key = int(datetime.now().strftime('%Y%m%d'))
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.begin() as conn:
        order = conn.execute(
            text("SELECT Status FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()

        if not order:
            return jsonify({'error': 'Order not found'}), 404

        if order[0] != 'InProgress':
            return jsonify({'error': f'Cannot complete order in {order[0]} status'}), 400

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'Completed', ActualEndDateKey = :today
                WHERE ProductionOrderId = :oid
            """),
            {'today': today_key, 'oid': order_id}
        )

    return jsonify({
        'message': 'Order completed',
        'actualEndDateKey': today_key,
        'actualEndDateFormatted': format_date_key(today_key)
    })


@api_bp.route('/orders/<string:order_id>/close', methods=['POST'])
@login_required
def close_job_order(order_id):
    """Close the order."""
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.begin() as conn:
        order = conn.execute(
            text("SELECT Status FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()

        if not order:
            return jsonify({'error': 'Order not found'}), 404

        if order[0] != 'Completed':
            return jsonify({'error': f'Cannot close order in {order[0]} status'}), 400

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'Closed'
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id}
        )

    return jsonify({'message': 'Order closed'})


@api_bp.route('/orders/<string:order_id>/to-supplier', methods=['POST'])
@login_required
def issue_to_supplier(order_id):
    """Issue order to supplier (for subcontract orders)."""
    data = request.get_json()
    supplier_id = data.get('supplierId')
    po_number = data.get('poNumber', '')
    tenant_id = _tenant_id()

    if not supplier_id:
        return jsonify({'error': 'Supplier ID required'}), 400

    engine = get_engine()
    with engine.begin() as conn:
        order = conn.execute(
            text("SELECT Status, OrderType, TenantID FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()

        if not order:
            return jsonify({'error': 'Order not found'}), 404

        if order[1] != 'Subcontract':
            return jsonify({'error': 'Order is not a subcontract order'}), 400

        parent_tenant = order[2] if order[2] is not None else tenant_id
        po_id = po_number or str(uuid.uuid4()).upper()
        conn.execute(
            text("""
                INSERT INTO t_ProductionOrderPurchaseOrder
                (LinkID, ProductionOrderID, PurchaseOrderID, Status, CreatedDateKey)
                VALUES (:lid, :oid, :po, 'Issued', :date)
            """),
            {
                'lid': str(uuid.uuid4()).upper(),
                'oid': order_id,
                'po': po_id,
                'date': str(int(datetime.now().strftime('%Y%m%d')))
            }
        )

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'Released'
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id}
        )

    return jsonify({'message': 'Order issued to supplier'})


@api_bp.route('/orders/<string:order_id>/receive', methods=['POST'])
@login_required
def receive_from_supplier(order_id):
    """Receive materials from supplier (for subcontract orders)."""
    data = request.get_json()
    po_id = data.get('purchaseOrderId')
    received_qty = data.get('receivedQuantity', 0)
    tenant_id = _tenant_id()

    if not po_id or received_qty <= 0:
        return jsonify({'error': 'PO ID and quantity required'}), 400

    engine = get_engine()
    with engine.begin() as conn:
        parent = conn.execute(
            text("SELECT 1 FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()
        if not parent:
            return jsonify({'error': 'Order not found'}), 404

        conn.execute(
            text("""
                UPDATE t_ProductionOrderPurchaseOrder
                SET Status = 'Received',
                    CreatedDateKey = :date
                WHERE ProductionOrderID = :oid AND PurchaseOrderID = :po
            """),
            {
                'oid': order_id,
                'po': po_id,
                'date': str(int(datetime.now().strftime('%Y%m%d')))
            }
        )

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'InProgress'
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id}
        )

    return jsonify({'message': 'Supplier material received'})


@api_bp.route('/orders/<string:order_id>/purchase-orders', methods=['GET'])
@login_required
def get_order_purchase_orders(order_id):
    """Get purchase orders for an order (for receive from supplier dropdown)."""
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.connect() as conn:
        parent = conn.execute(
            text("SELECT 1 FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()
        if not parent:
            return jsonify({'error': 'Order not found'}), 404

        rows = conn.execute(
            text("""
                SELECT PurchaseOrderID, Status, CreatedDateKey
                FROM t_ProductionOrderPurchaseOrder
                WHERE ProductionOrderID = :oid AND Status != 'Received'
            """),
            {'oid': order_id}
        ).fetchall()

    purchase_orders = []
    for r in rows:
        created_date_key = r[2]
        try:
            dk_int = int(created_date_key) if created_date_key else None
        except (TypeError, ValueError):
            dk_int = None
        purchase_orders.append({
            'purchaseOrderId': r[0],
            'status': r[1],
            'createdDateKey': dk_int,
            'createdDateFormatted': format_date_key(dk_int) if dk_int else ''
        })
    return jsonify(purchase_orders)


@api_bp.route('/orders/<string:order_id>/workflow', methods=['GET'])
@login_required
def get_order_workflow(order_id):
    """Get workflow status for an order - Direct database query."""
    try:
        tenant_id = _tenant_id()
        engine = get_engine()
        with engine.connect() as conn:
            order = conn.execute(
                text("SELECT WorkflowID FROM t_ProductionOrder "
                     "WHERE ProductionOrderId = :oid "
                     "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
                {'oid': order_id, 'tenant_id': tenant_id}
            ).first()

            if not order or not order[0]:
                return jsonify({
                    'has_workflow': False,
                    'message': 'No workflow associated with this order'
                }), 200

            workflow_id = order[0]

            workflow = conn.execute(
                text("""
                    SELECT TOP 1
                        w.WorkflowID,
                        w.Status,
                        w.CurrentStep,
                        wf.WorkflowName,
                        wf.Steps,
                        w.CreatedDateKey,
                        w.StartedDateKey,
                        w.CompletedDateKey,
                        w.AssignedTo,
                        u.FullName as AssignedToName,
                        w.DueDateKey,
                        wf.WorkflowCode
                    FROM t_Workflow w
                    JOIN t_WorkflowDefinitions wf ON w.WorkflowTemplateID = wf.WorkflowID
                    LEFT JOIN t_Users u ON w.AssignedTo = u.UserID
                    WHERE w.WorkflowID = :wfid
                """),
                {'wfid': workflow_id}
            ).first()

            if not workflow:
                return jsonify({
                    'has_workflow': False,
                    'message': f'Workflow ID {workflow_id} not found'
                }), 200

            try:
                current_step = int(workflow[2] or 0)
            except (ValueError, TypeError):
                current_step = 0

            steps_json = workflow[4] if workflow[4] else '[]'
            try:
                steps = json.loads(steps_json) if isinstance(steps_json, str) else steps_json
            except:
                steps = []

            current_step_name = 'Complete'
            current_step_role = None

            if steps and current_step > 0:
                step_index = current_step - 1
                if step_index < len(steps):
                    current_step_name = steps[step_index].get('name', f'Step {current_step}')
                    current_step_role = steps[step_index].get('role', None)

            created_date_key = workflow[5]
            started_date_key = workflow[6]
            completed_date_key = workflow[7]
            due_date_key = workflow[10]

            return jsonify({
                'has_workflow': True,
                'workflow': {
                    'workflowId': workflow[0],
                    'status': workflow[1] or 'Pending',
                    'currentStep': current_step,
                    'workflowName': workflow[3],
                    'steps': steps,
                    'currentStepName': current_step_name,
                    'currentStepRole': current_step_role,
                    'createdDateKey': created_date_key,
                    'createdDateFormatted': format_date_key(int(created_date_key)) if created_date_key else '',
                    'startedDateKey': started_date_key,
                    'startedDateFormatted': format_date_key(int(started_date_key)) if started_date_key else '',
                    'completedDateKey': completed_date_key,
                    'completedDateFormatted': format_date_key(int(completed_date_key)) if completed_date_key else '',
                    'assignedTo': workflow[8],
                    'assignedToName': workflow[9] or 'Not Assigned',
                    'dueDateKey': due_date_key,
                    'dueDateFormatted': format_date_key(int(due_date_key)) if due_date_key else '',
                    'workflowCode': workflow[11],
                    'isComplete': workflow[1] == 'Completed'
                }
            }), 200

    except Exception as e:
        current_app.logger.error(f"Error getting workflow: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


@api_bp.route('/orders/<string:order_id>/hierarchy', methods=['GET'])
@login_required
def get_order_hierarchy_endpoint(order_id):
    """Get the full order hierarchy (parent and all children)."""
    try:
        from app.services.bom_service import get_order_hierarchy
        hierarchy = get_order_hierarchy(order_id)
        return jsonify(hierarchy), 200
    except Exception as e:
        current_app.logger.error(f"Error getting hierarchy: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 500


# ============================================================================
# PRODUCT / BOM / ROUTING ENDPOINTS
# ============================================================================

@api_bp.route('/production-orders/products-search')
@login_required
def product_search():
    """Search products for dropdown - tenant-scoped."""
    q = request.args.get('q', '')
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT TOP 20 ProductId, descEnglish, descFarsi
                FROM t_Product 
                WHERE (ProductId LIKE :pattern OR descEnglish LIKE :pattern OR descFarsi LIKE :pattern)
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'pattern': f'%{q}%', 'tenant_id': tenant_id}
        ).fetchall()

    lang = session.get('lang', 'en')
    products = []
    for r in rows:
        name = r[1]
        if lang != 'en' and r[2] and str(r[2]).strip():
            name = r[2]
        products.append({
            'id': r[0],
            'name': name,
            'descEnglish': r[1],
            'descFarsi': r[2]
        })
    return jsonify(products)


@api_bp.route('/products/<string:product_id>/bom', methods=['GET'])
@login_required
def get_product_bom(product_id):
    """Get BOM for a product."""
    tenant_id = _tenant_id()
    today_sql = get_today_datekey_sql()
    engine = get_engine()

    with engine.connect() as conn:
        rows = conn.execute(
            text(f"""
                SELECT b.ComponentProductID,
                       CAST(b.Quantity AS DECIMAL(18,4)) AS Quantity,
                       CAST(b.ScrapFactor AS DECIMAL(18,4)) AS ScrapFactor,
                       p.descEnglish AS Description,
                       CAST(COALESCE(ioh.Qty, 0) AS DECIMAL(18,4)) AS Available
                FROM t_BOM b
                LEFT JOIN t_Product p ON b.ComponentProductID = p.ProductId
                LEFT JOIN t_InventoryOnHand ioh ON b.ComponentProductID = ioh.ProductID
                WHERE b.ParentProductID = :pid
                  AND (b.TenantID = :tenant_id OR :tenant_id = 0)
                  AND (b.ObsoleteDateKey IS NULL OR CAST(b.ObsoleteDateKey AS INT) > {today_sql})
                ORDER BY CAST(b.BOMLevel AS INT), CAST(b.OperationSequence AS INT)
            """),
            {'pid': product_id, 'tenant_id': tenant_id}
        ).fetchall()

    components = []
    for r in rows:
        qty = float(r[1] or 0)
        scrap = float(r[2] or 0)
        required = qty * (1 + scrap / 100.0)
        avail = float(r[4] or 0)
        shortage = max(0, required - avail)
        components.append({
            'componentId': r[0],
            'quantity': qty,
            'scrapFactor': scrap,
            'description': r[3] or '',
            'available': avail,
            'requiredWithScrap': required,
            'shortage': shortage,
            'status': 'Shortage' if shortage > 0 else 'Available'
        })
    return jsonify(components)


@api_bp.route('/products/<string:product_id>/routing', methods=['GET'])
@login_required
def get_product_routing(product_id):
    """Get routing for a product."""
    tenant_id = _tenant_id()
    today_sql = get_today_datekey_sql()
    engine = get_engine()

    with engine.connect() as conn:
        rows = conn.execute(
            text(f"""
                SELECT wcr.OperationSequence, wcr.WorkCenterID, 
                       wc.Name as WorkCenterName,
                       CAST(wcr.SetupTimeHours AS DECIMAL(18,4)) AS SetupTimeHours,
                       CAST(wcr.RunTimeHoursPerUnit AS DECIMAL(18,4)) AS RunTimeHoursPerUnit,
                       CAST(wcr.SetupTimeHours AS DECIMAL(18,4)) + CAST(wcr.RunTimeHoursPerUnit AS DECIMAL(18,4)) AS TotalTime
                FROM t_WorkCenterRouting wcr
                LEFT JOIN t_WorkCenter wc ON wcr.WorkCenterID = wc.WorkCenterID
                LEFT JOIN t_Product p ON wcr.ProductID = p.ProductId
                WHERE wcr.ProductID = :pid
                  AND (p.TenantID = :tenant_id OR :tenant_id = 0)
                  AND (wcr.ObsoleteDateKey IS NULL OR wcr.ObsoleteDateKey > {today_sql})
                ORDER BY CAST(wcr.OperationSequence AS INT)
            """),
            {'pid': product_id, 'tenant_id': tenant_id}
        ).fetchall()

    operations = []
    for r in rows:
        operations.append({
            'sequence': r[0],
            'workCenter': r[1],
            'workCenterName': r[2] or r[1],
            'setupTime': float(r[3] or 0),
            'runTime': float(r[4] or 0),
            'totalTime': float(r[5] or 0)
        })
    return jsonify(operations)


@api_bp.route('/products/<string:product_id>/quality', methods=['GET'])
@login_required
def get_product_quality(product_id):
    """Get quality operations for a product."""
    tenant_id = _tenant_id()
    engine = get_engine()

    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT qom.Name, qom.Category, qra.OperationSequence,
                       qra.IsRequired, qra.SamplingSize
                FROM t_QualityRoutingAssignment qra
                JOIN t_QualityOperationMaster qom ON qra.QCOperationID = qom.DefinitionID
                JOIN t_Product p ON qra.ProductID = p.ProductId
                WHERE qra.ProductID = :pid
                  AND (p.TenantID = :tenant_id OR :tenant_id = 0)
                  AND qom.IsActive = '1'
                ORDER BY CAST(qra.OperationSequence AS INT)
            """),
            {'pid': product_id, 'tenant_id': tenant_id}
        ).fetchall()

    quality_ops = []
    for r in rows:
        quality_ops.append({
            'name': r[0],
            'category': r[1] or 'General',
            'sequence': r[2] or 0,
            'isCritical': str(r[3]) == '1' if r[3] is not None else False,
            'samplingSize': r[4] or 1
        })
    return jsonify(quality_ops)


@api_bp.route('/products/<string:product_id>/versions', methods=['GET'])
@login_required
def get_product_versions(product_id):
    """Get product versions."""
    engine = get_engine()
    with engine.connect() as conn:
        bom_count = conn.execute(
            text("SELECT COUNT(*) FROM t_BOM WHERE ParentProductID = :pid"),
            {'pid': product_id}
        ).scalar() or 0
        bom_version = 1 if bom_count == 0 else bom_count

        routing_count = conn.execute(
            text("SELECT COUNT(*) FROM t_WorkCenterRouting WHERE ProductID = :pid"),
            {'pid': product_id}
        ).scalar() or 0
        routing_version = 1 if routing_count == 0 else routing_count

        eng_version = 1

    return jsonify({
        'bomVersion': bom_version,
        'routingVersion': routing_version,
        'engineeringVersion': eng_version
    })


# ============================================================================
# CRM/ORDERS API ENDPOINTS
# ============================================================================

@api_bp.route('/crm/customers/list', methods=['GET'])
@login_required
def customers_list():
    """List all customers for dropdown — from t_companies (has TenantID)."""
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT companyID AS CustomerID, Name AS CustomerName
                FROM t_companies 
                WHERE IsCustomer = '1'
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
                ORDER BY Name
            """),
            {'tenant_id': tenant_id}
        ).fetchall()
    return jsonify([{'CustomerID': r[0], 'CustomerName': r[1]} for r in rows])


@api_bp.route('/crm/orders/list', methods=['GET'])
@login_required
def crm_orders_list():
    """List sales orders for dropdown."""
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT SalesOrderID, CustomerID, ProductID, Qty 
                FROM t_SalesOrder 
                WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                ORDER BY SalesOrderID DESC
            """),
            {'tenant_id': tenant_id}
        ).fetchall()

    orders = []
    for r in rows:
        orders.append({
            'id': r[0],
            'customerId': r[1],
            'productId': r[2],
            'qty': r[3],
            'display': f"{r[0]} - {r[1]}"
        })
    return jsonify(orders)


@api_bp.route('/projects/list', methods=['GET'])
@login_required
def projects_list_endpoint():
    """List all projects for dropdown."""
    tenant_id = _tenant_id()
    lang = session.get('lang', 'en')

    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT ProjectID, ProjectName, ProjectNameLocal
                FROM t_Project 
                WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                ORDER BY ProjectName
            """),
            {'tenant_id': tenant_id}
        ).fetchall()

    projects = []
    for r in rows:
        name = r[1]
        if lang != 'en' and r[2] and str(r[2]).strip():
            name = r[2]

        projects.append({
            'ProjectID': r[0],
            'ProjectName': name,
            'ProjectNameEnglish': r[1],
            'ProjectNameLocal': r[2]
        })

    return jsonify(projects)


@api_bp.route('/crm/projects/list', methods=['GET'])
@login_required
def crm_projects_list():
    """List all projects for dropdown - tenant-scoped."""
    tenant_id = _tenant_id()
    lang = session.get('lang', 'en')

    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT ProjectID, ProjectName, ProjectNameLocal
                FROM t_Project 
                WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                  AND (Status = 'Active' OR Status IS NULL)
                ORDER BY ProjectName
            """),
            {'tenant_id': tenant_id}
        ).fetchall()

    projects = []
    for r in rows:
        name = r[1]
        if lang != 'en' and r[2] and str(r[2]).strip():
            name = r[2]

        projects.append({
            'ProjectID': r[0],
            'ProjectName': name,
            'ProjectNameEnglish': r[1],
            'ProjectNameLocal': r[2]
        })

    return jsonify(projects)


# ============================================================================
# WORKFLOW STATUS PROXY
# ============================================================================

@api_bp.route('/workflow/status/<entity_type>/<entity_id>', methods=['GET'])
@login_required
def workflow_status_proxy(entity_type, entity_id):
    """Proxy to workflow module status endpoint."""
    response, error = call_workflow_api(f'/status/{entity_type}/{entity_id}', 'GET')

    if error == 'not_found':
        return jsonify({'error': 'Workflow not found'}), 404
    elif error:
        return jsonify({'error': error}), 503

    return jsonify(response)


# ============================================================================
# EXPORT ENDPOINTS
# ============================================================================

@api_bp.route('/export-csv', methods=['GET'])
@login_required
def export_csv_legacy():
    """Legacy export endpoint."""
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM t_ProductionOrder")).fetchall()
        col_names = [desc[0] for desc in conn.execute(text("SELECT TOP 0 * FROM t_ProductionOrder")).cursor.description]
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(col_names)
    for row in rows:
        writer.writerow(row)
    return Response(output.getvalue(), mimetype='text/csv',
                    headers={"Content-Disposition": "attachment;filename=production_orders.csv"})


# ============================================================================
# WORKSTATIONS API ENDPOINTS (Page 19)
# ============================================================================

@api_bp.route('/workstations/stats', methods=['GET'])
@login_required
def workstations_stats():
    """KPI counts for workstations."""
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.connect() as conn:
        total = conn.execute(
            text("SELECT COUNT(*) FROM t_WorkCenter WHERE (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'tenant_id': tenant_id}
        ).scalar() or 0

        internal = conn.execute(
            text("SELECT COUNT(*) FROM t_WorkCenter WHERE Type = 'Internal' AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'tenant_id': tenant_id}
        ).scalar() or 0

        external = conn.execute(
            text("SELECT COUNT(*) FROM t_WorkCenter WHERE Type = 'External' AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'tenant_id': tenant_id}
        ).scalar() or 0

        ecos = 0

    return jsonify({
        'total': total,
        'internal': internal,
        'external': external,
        'pendingEcos': ecos
    })


@api_bp.route('/workstations', methods=['GET'])
@login_required
def list_workstations():
    """List workstations with filters."""
    tenant_id = _tenant_id()
    lang = session.get('lang', 'en')

    work_type = request.args.get('type')
    active_only = request.args.get('active_only')
    search = request.args.get('search', '')

    engine = get_engine()
    params = {'tenant_id': tenant_id}

    conditions = ["(TenantID = :tenant_id OR :tenant_id = 0)"]

    if work_type and work_type != 'All':
        conditions.append("Type = :type")
        params['type'] = work_type

    if active_only == 'true':
        conditions.append("IsActive = '1' AND (IsArchived = '0' OR IsArchived IS NULL)")

    if search:
        conditions.append("(WorkCenterID LIKE :search OR Name LIKE :search OR NameLocal LIKE :search)")
        params['search'] = f'%{search}%'

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT WorkCenterID, Name, NameLocal, Type, Location,
               CapacityHours, MaxConcurrentJobs, HourlyRate, CurrencyCode,
               IsActive, IsArchived, Description, DescriptionLocal,
               EffectiveStartDateKey, EffectiveEndDateKey
        FROM t_WorkCenter
        WHERE {where_clause}
        ORDER BY IsActive DESC, Name
    """

    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()

    workstations = []
    for r in rows:
        name = r[1] if lang != 'fa' or not r[2] else r[2]
        description = r[11] if lang != 'fa' or not r[12] else r[12]

        effective_start_key = r[13]
        effective_end_key = r[14]

        workstations.append({
            'id': r[0],
            'name': name,
            'WorkCenterID': r[0],
            'Name': name,
            'NameLocal': r[2],
            'Type': r[3] or 'Internal',
            'Location': r[4] or '',
            'CapacityHours': r[5] or 0,
            'MaxConcurrentJobs': r[6] or 1,
            'HourlyRate': r[7] or 0,
            'CurrencyCode': r[8] or 'USD',
            'IsActive': str(r[9]) == '1' if r[9] is not None else False,
            'IsArchived': str(r[10]) == '1' if r[10] is not None else False,
            'Description': description,
            'EffectiveStartDateKey': effective_start_key,
            'EffectiveStartDateFormatted': format_date_key(int(effective_start_key)) if effective_start_key else '',
            'EffectiveEndDateKey': effective_end_key,
            'EffectiveEndDateFormatted': format_date_key(int(effective_end_key)) if effective_end_key else ''
        })

    return jsonify(workstations)


@api_bp.route('/workstations/<string:workstation_id>', methods=['GET'])
@login_required
def get_workstation(workstation_id):
    """Get workstation detail."""
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT WorkCenterID, Name, NameLocal, Type, Location,
                       CapacityHours, MaxConcurrentJobs, HourlyRate, CurrencyCode,
                       IsActive, IsArchived, Description, DescriptionLocal,
                       EffectiveStartDateKey, EffectiveEndDateKey,
                       SkillsRequired, CreatedDateKey, ModifiedDateKey
                FROM t_WorkCenter
                WHERE WorkCenterID = :wid
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'wid': workstation_id, 'tenant_id': tenant_id}
        ).first()

        if not row:
            return jsonify({'error': 'Workstation not found'}), 404

        effective_start_key = row[13]
        effective_end_key = row[14]
        created_date_key = row[16]
        modified_date_key = row[17]

        return jsonify({
            'WorkCenterID': row[0],
            'Name': row[1],
            'NameLocal': row[2],
            'Type': row[3] or 'Internal',
            'Location': row[4] or '',
            'CapacityHours': row[5] or 0,
            'MaxConcurrentJobs': row[6] or 1,
            'HourlyRate': row[7] or 0,
            'CurrencyCode': row[8] or 'USD',
            'IsActive': 1 if str(row[9]) == '1' else 0,
            'IsArchived': 1 if str(row[10]) == '1' else 0,
            'Description': row[11] or '',
            'DescriptionLocal': row[12] or '',
            'EffectiveStartDateKey': effective_start_key,
            'EffectiveStartDateFormatted': format_date_key(int(effective_start_key)) if effective_start_key else '',
            'EffectiveEndDateKey': effective_end_key,
            'EffectiveEndDateFormatted': format_date_key(int(effective_end_key)) if effective_end_key else '',
            'SkillsRequired': json.loads(row[15]) if row[15] else [],
            'CreatedDateKey': created_date_key,
            'CreatedDateFormatted': format_date_key(int(created_date_key)) if created_date_key else '',
            'ModifiedDateKey': modified_date_key,
            'ModifiedDateFormatted': format_date_key(int(modified_date_key)) if modified_date_key else ''
        })


@api_bp.route('/workstations', methods=['POST'])
@login_required
def create_workstation():
    """Create a new workstation."""
    data = request.get_json()
    tenant_id = _tenant_id()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    if not data.get('name') or not data.get('workstationId'):
        return jsonify({'error': 'Code and Name are required'}), 400

    engine = get_engine()
    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT 1 FROM t_WorkCenter WHERE WorkCenterID = :wid"),
            {'wid': data['workstationId']}
        ).first()

        if existing:
            return jsonify({'error': f'Workstation ID {data["workstationId"]} already exists'}), 400

        conn.execute(
            text("""
                INSERT INTO t_WorkCenter (
                    WorkCenterID, Name, NameLocal, Type, Location,
                    CapacityHours, MaxConcurrentJobs, HourlyRate, CurrencyCode,
                    IsActive, IsArchived, Description, DescriptionLocal,
                    EffectiveStartDateKey, EffectiveEndDateKey,
                    SkillsRequired, CreatedDateKey, TenantID
                ) VALUES (
                    :id, :name, :name_local, :type, :location,
                    :capacity, :max_jobs, :rate, :currency,
                    :active, '0', :desc, :desc_local,
                    :start_date, :end_date,
                    :skills, :created, :tenant_id
                )
            """),
            {
                'id': data['workstationId'],
                'name': data['name'],
                'name_local': data.get('nameLocal', ''),
                'type': data.get('type', 'Internal'),
                'location': data.get('location', ''),
                'capacity': str(data.get('capacityHours', 0)),
                'max_jobs': str(data.get('maxConcurrentJobs', 1)),
                'rate': str(data.get('hourlyRate', 0)),
                'currency': data.get('currencyCode', 'USD'),
                'active': '1' if data.get('isActive', True) else '0',
                'desc': data.get('description', ''),
                'desc_local': data.get('descriptionLocal', ''),
                'start_date': str(data.get('effectiveStartDateKey')) if data.get('effectiveStartDateKey') else None,
                'end_date': str(data.get('effectiveEndDateKey')) if data.get('effectiveEndDateKey') else None,
                'skills': json.dumps(data.get('skillsRequired', [])),
                'created': str(today_key),
                'tenant_id': tenant_id
            }
        )

    return jsonify({
        'message': 'Workstation created',
        'createdDateKey': today_key,
        'createdDateFormatted': format_date_key(today_key)
    }), 201


@api_bp.route('/workstations/<string:workstation_id>', methods=['PUT'])
@login_required
def update_workstation(workstation_id):
    """Update a workstation."""
    data = request.get_json()
    tenant_id = _tenant_id()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    engine = get_engine()
    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT 1 FROM t_WorkCenter WHERE WorkCenterID = :wid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'wid': workstation_id, 'tenant_id': tenant_id}
        ).first()

        if not existing:
            return jsonify({'error': 'Workstation not found'}), 404

        updates = []
        params = {'wid': workstation_id, 'modified': str(today_key)}

        field_map = {
            'name': 'Name',
            'nameLocal': 'NameLocal',
            'type': 'Type',
            'location': 'Location',
            'capacityHours': 'CapacityHours',
            'maxConcurrentJobs': 'MaxConcurrentJobs',
            'hourlyRate': 'HourlyRate',
            'currencyCode': 'CurrencyCode',
            'isActive': 'IsActive',
            'description': 'Description',
            'descriptionLocal': 'DescriptionLocal',
            'effectiveStartDateKey': 'EffectiveStartDateKey',
            'effectiveEndDateKey': 'EffectiveEndDateKey'
        }

        for key, db_col in field_map.items():
            if key in data:
                updates.append(f"{db_col} = :{key}")
                val = data[key]
                if isinstance(val, bool):
                    params[key] = '1' if val else '0'
                elif val is None:
                    params[key] = None
                else:
                    params[key] = str(val)

        if 'skillsRequired' in data:
            updates.append("SkillsRequired = :skills")
            params['skills'] = json.dumps(data['skillsRequired'])

        if updates:
            updates.append("ModifiedDateKey = :modified")
            sql = f"UPDATE t_WorkCenter SET {', '.join(updates)} WHERE WorkCenterID = :wid"
            conn.execute(text(sql), params)

    return jsonify({
        'message': 'Workstation updated',
        'modifiedDateKey': today_key,
        'modifiedDateFormatted': format_date_key(today_key)
    })


@api_bp.route('/workstations/<string:workstation_id>/archive', methods=['POST'])
@login_required
def archive_workstation(workstation_id):
    """Archive a workstation."""
    tenant_id = _tenant_id()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    engine = get_engine()
    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT 1 FROM t_WorkCenter WHERE WorkCenterID = :wid "
                 "AND (IsArchived = '0' OR IsArchived IS NULL) "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'wid': workstation_id, 'tenant_id': tenant_id}
        ).first()

        if not existing:
            return jsonify({'error': 'Workstation not found or already archived'}), 404

        conn.execute(
            text("""
                UPDATE t_WorkCenter
                SET IsArchived = '1', IsActive = '0', ModifiedDateKey = :modified
                WHERE WorkCenterID = :wid
            """),
            {'wid': workstation_id, 'modified': str(today_key)}
        )

    return jsonify({
        'message': 'Workstation archived',
        'modifiedDateKey': today_key,
        'modifiedDateFormatted': format_date_key(today_key)
    })


@api_bp.route('/workstations/<string:workstation_id>/copy', methods=['POST'])
@login_required
def copy_workstation(workstation_id):
    """Copy a workstation."""
    data = request.get_json()
    new_id = data.get('newId')
    tenant_id = _tenant_id()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    if not new_id:
        return jsonify({'error': 'New code required'}), 400

    engine = get_engine()
    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT 1 FROM t_WorkCenter WHERE WorkCenterID = :wid"),
            {'wid': new_id}
        ).first()

        if existing:
            return jsonify({'error': f'Workstation ID {new_id} already exists'}), 400

        row = conn.execute(
            text("""
                SELECT Name, NameLocal, Type, Location,
                       CapacityHours, MaxConcurrentJobs, HourlyRate, CurrencyCode,
                       Description, DescriptionLocal, SkillsRequired, TenantID
                FROM t_WorkCenter
                WHERE WorkCenterID = :wid
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'wid': workstation_id, 'tenant_id': tenant_id}
        ).first()

        if not row:
            return jsonify({'error': 'Source workstation not found'}), 404

        source_tenant = row[11] if row[11] is not None else tenant_id

        conn.execute(
            text("""
                INSERT INTO t_WorkCenter (
                    WorkCenterID, Name, NameLocal, Type, Location,
                    CapacityHours, MaxConcurrentJobs, HourlyRate, CurrencyCode,
                    IsActive, IsArchived, Description, DescriptionLocal,
                    SkillsRequired, CreatedDateKey, TenantID
                ) VALUES (
                    :id, :name, :name_local, :type, :location,
                    :capacity, :max_jobs, :rate, :currency,
                    '1', '0', :desc, :desc_local,
                    :skills, :created, :tenant_id
                )
            """),
            {
                'id': new_id,
                'name': row[0] + ' (Copy)',
                'name_local': (row[1] or '') + ' (کپی)' if row[1] else '',
                'type': row[2] or 'Internal',
                'location': row[3] or '',
                'capacity': row[4] or '0',
                'max_jobs': row[5] or '1',
                'rate': row[6] or '0',
                'currency': row[7] or 'USD',
                'desc': row[8] or '',
                'desc_local': row[9] or '',
                'skills': row[10] or '[]',
                'created': str(today_key),
                'tenant_id': source_tenant
            }
        )

    return jsonify({
        'message': 'Workstation copied',
        'newId': new_id,
        'createdDateKey': today_key,
        'createdDateFormatted': format_date_key(today_key)
    })


# ============================================================================
# MACHINE MANAGEMENT API ENDPOINTS (Page 20)
# ============================================================================

@api_bp.route('/machines/stats', methods=['GET'])
@login_required
def machines_stats():
    """KPI counts for machines."""
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT Status, COUNT(*) as cnt
                FROM t_Machine
                WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                GROUP BY Status
            """),
            {'tenant_id': tenant_id}
        ).fetchall()

    counts = {row[0]: row[1] for row in rows}

    return jsonify({
        'available': counts.get('Available', 0),
        'running': counts.get('Running', 0),
        'maintenance': counts.get('Maintenance', 0),
        'down': counts.get('Down', 0)
    })


@api_bp.route('/machines', methods=['GET'])
@login_required
def list_machines():
    """List machines with filters."""
    tenant_id = _tenant_id()
    lang = session.get('lang', 'en')

    workstation_id = request.args.get('workstation_id')
    status = request.args.get('status')
    active_only = request.args.get('active_only') == 'true'
    search = request.args.get('search', '')

    engine = get_engine()
    params = {'tenant_id': tenant_id}

    conditions = ["(m.TenantID = :tenant_id OR :tenant_id = 0)"]

    if workstation_id:
        conditions.append("m.WorkCenterID = :wc")
        params['wc'] = workstation_id

    if status:
        conditions.append("m.Status = :status")
        params['status'] = status

    if active_only:
        conditions.append("m.IsActive = '1'")

    if search:
        conditions.append("(m.MachineCode LIKE :search OR m.MachineName LIKE :search)")
        params['search'] = f'%{search}%'

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT 
            m.MachineID,
            m.MachineCode,
            m.MachineName,
            m.WorkCenterID,
            wc.Name as WorkCenterName,
            wc.NameLocal as WorkCenterNameLocal,
            m.MachineType,
            m.Manufacturer,
            m.Model,
            m.SerialNumber,
            m.CapacityHours,
            m.HourlyRate,
            m.Currency,
            m.Status,
            m.CurrentJobID,
            m.IsActive,
            m.TenantID,
            po.ProductionOrderId as CurrentOrderId,
            p.descEnglish as CurrentProductName,
            p.descFarsi as CurrentProductNameFarsi,
            po.ProductId as CurrentProductId
        FROM t_Machine m
        LEFT JOIN t_WorkCenter wc ON m.WorkCenterID = wc.WorkCenterID
        LEFT JOIN t_ProductionOrder po ON m.CurrentJobID = po.ProductionOrderId
        LEFT JOIN t_Product p ON po.ProductId = p.ProductId
        WHERE {where_clause}
        ORDER BY m.Status, m.MachineName
    """

    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()

    machines = []
    for r in rows:
        wc_name = r[4] or r[3] or '-'
        if lang != 'en' and r[5] and str(r[5]).strip():
            wc_name = r[5]

        product_name = r[18]
        if lang != 'en' and r[19] and str(r[19]).strip():
            product_name = r[19]

        status_display = r[13] or 'Available'
        status_color = {
            'Available': 'success',
            'Running': 'primary',
            'Maintenance': 'warning',
            'Down': 'danger'
        }.get(status_display, 'secondary')

        try:
            capacity = float(r[10] or 0)
        except (ValueError, TypeError):
            capacity = 0

        try:
            hourly_rate = float(r[11] or 0)
        except (ValueError, TypeError):
            hourly_rate = 0

        currency = r[12] or 'USD'
        is_active = str(r[15]) == '1' if r[15] is not None else True

        machines.append({
            'id': r[0],
            'code': r[1],
            'name': r[2],
            'workstationId': r[3],
            'workstationName': wc_name,
            'machineType': r[6] or 'Standard',
            'manufacturer': r[7] or '',
            'model': r[8] or '',
            'serialNumber': r[9] or '',
            'capacityHours': capacity,
            'hourlyRate': hourly_rate,
            'currency': currency,
            'status': status_display,
            'statusColor': status_color,
            'statusBadge': f'<span class="badge bg-{status_color}">{status_display}</span>',
            'currentJobId': r[14],
            'currentOrderId': r[17],
            'currentProductName': product_name or 'N/A',
            'currentProductId': r[20],
            'isActive': is_active
        })

    return jsonify(machines)


@api_bp.route('/machines/<string:machine_id>', methods=['GET'])
@login_required
def get_machine(machine_id):
    """Get machine detail."""
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT 
                    m.MachineID,
                    m.MachineCode,
                    m.MachineName,
                    m.WorkCenterID,
                    wc.Name as WorkCenterName,
                    m.MachineType,
                    m.Manufacturer,
                    m.Model,
                    m.SerialNumber,
                    m.CapacityHours,
                    m.HourlyRate,
                    m.Currency,
                    m.Status,
                    m.CurrentJobID,
                    m.IsActive,
                    m.LastMaintenanceDateKey,
                    m.NextMaintenanceDateKey,
                    m.MaintenanceIntervalDays,
                    m.ShopFloorLocation,
                    m.CoordinatesX,
                    m.CoordinatesY
                FROM t_Machine m
                LEFT JOIN t_WorkCenter wc ON m.WorkCenterID = wc.WorkCenterID
                WHERE m.MachineID = :mid
                  AND (m.TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'mid': machine_id, 'tenant_id': tenant_id}
        ).first()

        if not row:
            return jsonify({'error': 'Machine not found'}), 404

    try:
        capacity = float(row[9] or 0)
    except (ValueError, TypeError):
        capacity = 0

    try:
        hourly_rate = float(row[10] or 0)
    except (ValueError, TypeError):
        hourly_rate = 0

    try:
        maintenance_interval = int(row[17] or 180)
    except (ValueError, TypeError):
        maintenance_interval = 180

    last_maintenance_key = row[15]
    next_maintenance_key = row[16]

    try:
        last_mk_int = int(last_maintenance_key) if last_maintenance_key else None
    except (ValueError, TypeError):
        last_mk_int = None
    try:
        next_mk_int = int(next_maintenance_key) if next_maintenance_key else None
    except (ValueError, TypeError):
        next_mk_int = None

    return jsonify({
        'id': row[0],
        'code': row[1],
        'name': row[2],
        'workstationId': row[3],
        'workstationName': row[4] or row[3],
        'machineType': row[5] or 'Standard',
        'manufacturer': row[6] or '',
        'model': row[7] or '',
        'serialNumber': row[8] or '',
        'capacityHours': capacity,
        'hourlyRate': hourly_rate,
        'currency': row[11] or 'USD',
        'status': row[12] or 'Available',
        'currentJobId': row[13],
        'isActive': str(row[14]) == '1' if row[14] is not None else True,
        'lastMaintenanceDateKey': last_mk_int,
        'lastMaintenanceDateFormatted': format_date_key(last_mk_int) if last_mk_int else '',
        'nextMaintenanceDateKey': next_mk_int,
        'nextMaintenanceDateFormatted': format_date_key(next_mk_int) if next_mk_int else '',
        'maintenanceIntervalDays': maintenance_interval,
        'shopFloorLocation': row[18] or '',
        'coordinatesX': row[19],
        'coordinatesY': row[20]
    })


@api_bp.route('/machines', methods=['POST'])
@login_required
def create_machine():
    """Create a new machine."""
    data = request.get_json()
    tenant_id = _tenant_id()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    if not data.get('code') or not data.get('name'):
        return jsonify({'error': 'Code and Name are required'}), 400

    engine = get_engine()
    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT 1 FROM t_Machine WHERE MachineCode = :code"),
            {'code': data['code']}
        ).first()

        if existing:
            return jsonify({'error': f'Machine code {data["code"]} already exists'}), 400

        machine_id = str(uuid.uuid4()).upper()

        conn.execute(
            text("""
                INSERT INTO t_Machine (
                    MachineID, MachineCode, MachineName, WorkCenterID, MachineType,
                    Manufacturer, Model, SerialNumber,
                    CapacityHours, HourlyRate, Currency,
                    Status, IsActive,
                    LastMaintenanceDateKey, MaintenanceIntervalDays,
                    ShopFloorLocation, CoordinatesX, CoordinatesY,
                    TenantID, CreatedDateKey
                ) VALUES (
                    :mid, :code, :name, :wc, :type,
                    :manufacturer, :model, :serial,
                    :capacity, :rate, :currency,
                    :status, :active,
                    :last_maintenance, :maintenance_interval,
                    :location, :x, :y,
                    :tenant_id, :created
                )
            """),
            {
                'mid': machine_id,
                'code': data['code'],
                'name': data['name'],
                'wc': data.get('workstationId'),
                'type': data.get('machineType', 'Standard'),
                'manufacturer': data.get('manufacturer', ''),
                'model': data.get('model', ''),
                'serial': data.get('serialNumber', ''),
                'capacity': str(data.get('capacityHours', 0)),
                'rate': str(data.get('hourlyRate', 0)),
                'currency': data.get('currency', 'USD'),
                'status': data.get('status', 'Available'),
                'active': '1' if data.get('isActive', True) else '0',
                'last_maintenance': str(data.get('lastMaintenanceDateKey')) if data.get('lastMaintenanceDateKey') else None,
                'maintenance_interval': str(data.get('maintenanceIntervalDays', 180)),
                'location': data.get('shopFloorLocation', ''),
                'x': str(data.get('coordinatesX')) if data.get('coordinatesX') is not None else None,
                'y': str(data.get('coordinatesY')) if data.get('coordinatesY') is not None else None,
                'tenant_id': tenant_id,
                'created': str(today_key)
            }
        )

    return jsonify({
        'message': 'Machine created',
        'machineId': machine_id,
        'createdDateKey': today_key,
        'createdDateFormatted': format_date_key(today_key)
    }), 201


@api_bp.route('/machines/<string:machine_id>', methods=['PUT'])
@login_required
def update_machine(machine_id):
    """Update a machine."""
    data = request.get_json()
    tenant_id = _tenant_id()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    engine = get_engine()
    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT 1 FROM t_Machine WHERE MachineID = :mid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'mid': machine_id, 'tenant_id': tenant_id}
        ).first()

        if not existing:
            return jsonify({'error': 'Machine not found'}), 404

        updates = []
        params = {'mid': machine_id, 'modified': str(today_key)}

        field_map = {
            'name': 'MachineName',
            'workstationId': 'WorkCenterID',
            'machineType': 'MachineType',
            'manufacturer': 'Manufacturer',
            'model': 'Model',
            'serialNumber': 'SerialNumber',
            'capacityHours': 'CapacityHours',
            'hourlyRate': 'HourlyRate',
            'currency': 'Currency',
            'status': 'Status',
            'isActive': 'IsActive',
            'lastMaintenanceDateKey': 'LastMaintenanceDateKey',
            'maintenanceIntervalDays': 'MaintenanceIntervalDays',
            'shopFloorLocation': 'ShopFloorLocation',
            'coordinatesX': 'CoordinatesX',
            'coordinatesY': 'CoordinatesY'
        }

        for key, db_col in field_map.items():
            if key in data:
                updates.append(f"{db_col} = :{key}")
                val = data[key]
                if isinstance(val, bool):
                    params[key] = '1' if val else '0'
                elif val is None:
                    params[key] = None
                else:
                    params[key] = str(val)

        if updates:
            updates.append("ModifiedDateKey = :modified")
            sql = f"UPDATE t_Machine SET {', '.join(updates)} WHERE MachineID = :mid"
            conn.execute(text(sql), params)

    return jsonify({
        'message': 'Machine updated',
        'modifiedDateKey': today_key,
        'modifiedDateFormatted': format_date_key(today_key)
    })


@api_bp.route('/machines/<string:machine_id>/assign', methods=['POST'])
@login_required
def assign_job_to_machine(machine_id):
    """Assign a job to a machine."""
    data = request.get_json()
    job_id = data.get('jobId')
    tenant_id = _tenant_id()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    if not job_id:
        return jsonify({'error': 'Job ID required'}), 400

    engine = get_engine()
    with engine.begin() as conn:
        machine = conn.execute(
            text("SELECT Status FROM t_Machine WHERE MachineID = :mid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'mid': machine_id, 'tenant_id': tenant_id}
        ).first()

        if not machine:
            return jsonify({'error': 'Machine not found'}), 404

        if machine[0] == 'Running':
            return jsonify({'error': 'Machine is already running a job'}), 400

        conn.execute(
            text("""
                UPDATE t_Machine
                SET Status = 'Running',
                    CurrentJobID = :job,
                    ModifiedDateKey = :date
                WHERE MachineID = :mid
            """),
            {'mid': machine_id, 'job': job_id, 'date': str(today_key)}
        )

    return jsonify({
        'message': f'Job {job_id} assigned to machine',
        'modifiedDateKey': today_key,
        'modifiedDateFormatted': format_date_key(today_key)
    })


@api_bp.route('/machines/<string:machine_id>/downtime', methods=['POST'])
@login_required
def record_machine_downtime(machine_id):
    """Record machine downtime."""
    data = request.get_json()
    tenant_id = _tenant_id()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    engine = get_engine()
    with engine.begin() as conn:
        machine = conn.execute(
            text("SELECT 1 FROM t_Machine WHERE MachineID = :mid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'mid': machine_id, 'tenant_id': tenant_id}
        ).first()

        if not machine:
            return jsonify({'error': 'Machine not found'}), 404

        conn.execute(
            text("""
                UPDATE t_Machine
                SET Status = 'Down',
                    ModifiedDateKey = :date
                WHERE MachineID = :mid
            """),
            {'mid': machine_id, 'date': str(today_key)}
        )

    return jsonify({
        'message': 'Downtime recorded',
        'modifiedDateKey': today_key,
        'modifiedDateFormatted': format_date_key(today_key)
    })


@api_bp.route('/machines/<string:machine_id>/complete', methods=['POST'])
@login_required
def complete_machine_job(machine_id):
    """Complete the current job on a machine."""
    tenant_id = _tenant_id()
    engine = get_engine()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    with engine.begin() as conn:
        machine = conn.execute(
            text("SELECT Status, CurrentJobID FROM t_Machine WHERE MachineID = :mid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'mid': machine_id, 'tenant_id': tenant_id}
        ).first()

        if not machine:
            return jsonify({'error': 'Machine not found'}), 404

        if machine[0] != 'Running':
            return jsonify({'error': 'Machine is not running a job'}), 400

        conn.execute(
            text("""
                UPDATE t_Machine
                SET Status = 'Available',
                    CurrentJobID = NULL,
                    ModifiedDateKey = :date
                WHERE MachineID = :mid
            """),
            {'mid': machine_id, 'date': str(today_key)}
        )

    return jsonify({
        'message': 'Job completed on machine',
        'modifiedDateKey': today_key,
        'modifiedDateFormatted': format_date_key(today_key)
    })


# ============================================================================
# SHOP FLOOR CONTROL API ENDPOINTS (Page 21)
# ============================================================================

@api_bp.route('/shop-floor/stats', methods=['GET'])
@login_required
def shop_floor_stats():
    """KPI counts for shop floor."""
    tenant_id = _tenant_id()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    engine = get_engine()

    with engine.connect() as conn:
        active = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_ProductionOrder 
                WHERE Status = 'InProgress' 
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'tenant_id': tenant_id}
        ).scalar() or 0

        completed = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_ProductionOrder 
                WHERE Status = 'Completed' 
                  AND ActualEndDateKey = :today
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'tenant_id': tenant_id, 'today': today_key}
        ).scalar() or 0

        downtime = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_ShopFloorTransactions 
                WHERE TransactionType = 'Downtime'
            """),
            {}
        ).scalar() or 0

        pass_rate = conn.execute(
            text("""
                SELECT 
                    COALESCE(ROUND(100.0 * SUM(CASE WHEN QualityStatus = 'Pass' THEN 1 ELSE 0 END) / 
                    NULLIF(SUM(CASE WHEN QualityStatus IN ('Pass', 'Fail') THEN 1 ELSE 0 END), 0), 1), 0) as pass_rate
                FROM t_ShopFloorTransactions 
                WHERE TransactionType = 'QualityCheck'
                  AND QualityStatus IN ('Pass', 'Fail')
            """),
            {}
        ).scalar() or 0

    return jsonify({
        'active': active,
        'completed': completed,
        'downtime': downtime,
        'passRate': pass_rate
    })


@api_bp.route('/shop-floor/jobs', methods=['GET'])
@login_required
def shop_floor_jobs():
    """Get active shop floor jobs with transactions."""
    tenant_id = _tenant_id()
    lang = session.get('lang', 'en')

    workstation_id = request.args.get('workstation_id')
    status = request.args.get('status')
    operator_id = request.args.get('operator_id')

    engine = get_engine()
    params = {'tenant_id': tenant_id}

    conditions = ["(po.TenantID = :tenant_id OR :tenant_id = 0)"]

    if workstation_id:
        conditions.append("po.MachineID IN (SELECT MachineID FROM t_Machine WHERE WorkCenterID = :wc)")
        params['wc'] = workstation_id

    if status:
        conditions.append("po.Status = :status")
        params['status'] = status
    else:
        conditions.append("po.Status IN ('InProgress', 'Released')")

    if operator_id:
        conditions.append("EXISTS (SELECT 1 FROM t_ShopFloorTransactions sft WHERE sft.ProductionOrderID = po.ProductionOrderId AND sft.OperatorID = :op)")
        params['op'] = operator_id

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT 
            po.ProductionOrderId,
            po.ProductId,
            p.descEnglish as ProductName,
            p.descFarsi as ProductNameFarsi,
            po.OrderQuantity,
            po.Status,
            po.StartDateKey,
            po.ActualStartDateKey,
            po.MachineID,
            m.MachineCode,
            m.MachineName,
            m.WorkCenterID,
            wc.Name as WorkCenterName,
            wc.NameLocal as WorkCenterNameLocal,
            COALESCE(SUM(CAST(pod.ActualQuantity AS DECIMAL(18,4))), 0) as CompletedQty,
            COALESCE(SUM(CAST(pod.YieldLoss AS DECIMAL(18,4))), 0) as YieldLoss,
            MAX(pod.OperationSequence) as OperationSequence,
            (SELECT TOP 1 OperatorID FROM t_ShopFloorTransactions 
             WHERE ProductionOrderID = po.ProductionOrderId 
               AND TransactionType = 'Start' 
             ORDER BY TransactionTime DESC) as OperatorId,
            (SELECT FullName FROM t_Users 
             WHERE UserID = (SELECT TOP 1 OperatorID FROM t_ShopFloorTransactions 
                             WHERE ProductionOrderID = po.ProductionOrderId 
                               AND TransactionType = 'Start' 
                             ORDER BY TransactionTime DESC)
            ) as OperatorName
        FROM t_ProductionOrder po
        LEFT JOIN t_Product p ON po.ProductId = p.ProductId
        LEFT JOIN t_Machine m ON po.MachineID = m.MachineID
        LEFT JOIN t_WorkCenter wc ON m.WorkCenterID = wc.WorkCenterID
        LEFT JOIN t_ProductionOrderDetail pod ON pod.ProductionOrderId = po.ProductionOrderId
        WHERE {where_clause}
        GROUP BY po.ProductionOrderId, po.ProductId, p.descEnglish, p.descFarsi,
                 po.OrderQuantity, po.Status, po.StartDateKey, po.ActualStartDateKey,
                 po.MachineID, m.MachineCode, m.MachineName, m.WorkCenterID,
                 wc.Name, wc.NameLocal
        ORDER BY po.Status DESC, po.StartDateKey DESC
    """

    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()

    jobs = []
    for r in rows:
        product_name = r[2]
        if lang != 'en' and r[3] and str(r[3]).strip():
            product_name = r[3]

        wc_name = r[12] or r[11] or '-'
        if lang != 'en' and r[13] and str(r[13]).strip():
            wc_name = r[13]

        status_display = r[5] or 'Draft'
        status_color = {
            'Draft': 'secondary',
            'Released': 'primary',
            'InProgress': 'info',
            'Completed': 'success',
            'Closed': 'dark',
            'Hold': 'warning',
            'Blocked': 'danger'
        }.get(status_display, 'secondary')

        start_date_key = r[6]
        actual_start_date_key = r[7]

        try:
            stk = int(start_date_key) if start_date_key else None
        except (ValueError, TypeError):
            stk = None
        try:
            ask = int(actual_start_date_key) if actual_start_date_key else None
        except (ValueError, TypeError):
            ask = None

        jobs.append({
            'id': r[0],
            'productId': r[1],
            'productName': product_name,
            'quantity': float(r[4] or 0),
            'status': status_display,
            'statusBadge': f'<span class="badge bg-{status_color}">{status_display}</span>',
            'startDateKey': stk,
            'startDateFormatted': format_date_key(stk) if stk else '',
            'actualStartDateKey': ask,
            'actualStartDateFormatted': format_date_key(ask) if ask else '',
            'machineId': r[8],
            'machineCode': r[9] or '-',
            'machineName': r[10] or '-',
            'workstationId': r[11],
            'workstationName': wc_name,
            'completedQty': float(r[14] or 0),
            'yieldLoss': float(r[15] or 0),
            'operationSequence': r[16] or 0,
            'operatorId': r[17],
            'operatorName': r[18] or 'Unassigned',
            'progress': round((float(r[14] or 0)) / (float(r[4] or 1)) * 100, 1) if r[4] else 0
        })

    return jsonify(jobs)


@api_bp.route('/shop-floor/start', methods=['POST'])
@login_required
def shop_floor_start_job():
    """Start a job on the shop floor."""
    data = request.get_json()
    order_id = data.get('orderId')
    workstation_id = data.get('workstationId')
    operator_id = data.get('operatorId') or current_user.get_id()
    machine_id = data.get('machineId')
    tenant_id = _tenant_id()

    if not order_id:
        return jsonify({'error': 'Order ID required'}), 400

    today_key = int(datetime.now().strftime('%Y%m%d'))
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    engine = get_engine()
    with engine.begin() as conn:
        order = conn.execute(
            text("SELECT Status, TenantID FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()

        if not order:
            return jsonify({'error': 'Order not found'}), 404

        if order[0] not in ['Released', 'Draft']:
            return jsonify({'error': f'Cannot start order in {order[0]} status'}), 400

        parent_tenant = order[1] if order[1] is not None else tenant_id

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'InProgress',
                    ActualStartDateKey = :date,
                    MachineID = :machine
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id, 'date': today_key, 'machine': machine_id}
        )

        conn.execute(
            text("""
                INSERT INTO t_ShopFloorTransactions (
                    TransactionID, ProductionOrderID, WorkCenterID, TransactionType,
                    TransactionTime, OperatorID, OrderId, Status,
                    StartTime, CreatedBy, TenantID
                ) VALUES (
                    :tid, :oid, :wc, 'Start', :now, :op, :oid, 'Active', :now, :user, :tenant_id
                )
            """),
            {
                'tid': str(uuid.uuid4()).upper(),
                'oid': order_id,
                'wc': workstation_id,
                'now': now,
                'op': operator_id,
                'user': current_user.get_id(),
                'tenant_id': parent_tenant
            }
        )

        conn.execute(
            text("""
                UPDATE t_ProductionOrderDetail
                SET Status = 'InProgress',
                    ActualStart = :now,
                    MachineID = :machine
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id, 'now': now, 'machine': machine_id}
        )

    return jsonify({
        'message': f'Job {order_id} started successfully',
        'actualStartDateKey': today_key,
        'actualStartDateFormatted': format_date_key(today_key)
    })


@api_bp.route('/shop-floor/quantity', methods=['POST'])
@login_required
def shop_floor_report_quantity():
    """Report quantity completed."""
    data = request.get_json()
    order_id = data.get('orderId')
    completed_qty = data.get('completedQuantity', 0)
    scrap_qty = data.get('scrapQuantity', 0)
    quality_status = data.get('qualityStatus', 'Pending')
    tenant_id = _tenant_id()

    if not order_id or completed_qty <= 0:
        return jsonify({'error': 'Order ID and valid quantity required'}), 400

    today_key = int(datetime.now().strftime('%Y%m%d'))
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    engine = get_engine()
    with engine.begin() as conn:
        order = conn.execute(
            text("SELECT OrderQuantity, Status, TenantID FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()

        if not order:
            return jsonify({'error': 'Order not found'}), 404

        parent_tenant = order[2] if order[2] is not None else tenant_id

        conn.execute(
            text("""
                UPDATE t_ProductionOrderDetail
                SET ActualQuantity = COALESCE(ActualQuantity, 0) + :qty,
                    YieldLoss = COALESCE(YieldLoss, 0) + :scrap
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id, 'qty': completed_qty, 'scrap': scrap_qty}
        )

        conn.execute(
            text("""
                INSERT INTO t_ShopFloorTransactions (
                    TransactionID, ProductionOrderID, TransactionType, TransactionTime,
                    Quantity, OperatorID, QualityStatus, OrderId,
                    ReportedQuantity, CreatedBy, TenantID
                ) VALUES (
                    :tid, :oid, 'Quantity', :now, :qty, :op, :status, :oid, :qty, :user, :tenant_id
                )
            """),
            {
                'tid': str(uuid.uuid4()).upper(),
                'oid': order_id,
                'now': now,
                'qty': str(completed_qty),
                'op': current_user.get_id(),
                'status': quality_status,
                'user': current_user.get_id(),
                'tenant_id': parent_tenant
            }
        )

        current_total = conn.execute(
            text("SELECT COALESCE(SUM(ActualQuantity), 0) FROM t_ProductionOrderDetail WHERE ProductionOrderId = :oid"),
            {'oid': order_id}
        ).scalar() or 0

        if float(current_total) >= float(order[0] or 0):
            new_status = 'Completed'
            conn.execute(
                text("""
                    UPDATE t_ProductionOrder
                    SET Status = 'Completed',
                        ActualEndDateKey = :today
                    WHERE ProductionOrderId = :oid
                """),
                {'oid': order_id, 'today': today_key}
            )
        else:
            new_status = 'InProgress'

    return jsonify({
        'message': 'Quantity reported',
        'status': new_status,
        'completedTotal': float(current_total),
        'plannedTotal': float(order[0] or 0)
    })


@api_bp.route('/shop-floor/downtime', methods=['POST'])
@login_required
def shop_floor_log_downtime():
    """Log machine downtime."""
    data = request.get_json()
    workstation_id = data.get('workstationId')
    reason = data.get('reason', '')
    notes = data.get('notes', '')
    tenant_id = _tenant_id()

    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO t_ShopFloorTransactions (
                    TransactionID, WorkCenterID, TransactionType, TransactionTime,
                    DowntimeReason, Notes, OperatorID, CreatedBy, TenantID
                ) VALUES (
                    :tid, :wc, 'Downtime', :now, :reason, :notes, :op, :user, :tenant_id
                )
            """),
            {
                'tid': str(uuid.uuid4()).upper(),
                'wc': workstation_id,
                'now': now,
                'reason': reason,
                'notes': notes,
                'op': current_user.get_id(),
                'user': current_user.get_id(),
                'tenant_id': tenant_id
            }
        )

    return jsonify({'message': 'Downtime logged'})


@api_bp.route('/shop-floor/inspect', methods=['POST'])
@login_required
def shop_floor_self_inspect():
    """Self-inspection for a job."""
    data = request.get_json()
    order_id = data.get('orderId')
    result = data.get('result')
    notes = data.get('notes', '')
    tenant_id = _tenant_id()

    if not order_id or result not in ['Pass', 'Fail']:
        return jsonify({'error': 'Order ID and valid result required'}), 400

    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    engine = get_engine()
    with engine.begin() as conn:
        parent = conn.execute(
            text("SELECT TenantID FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()
        if not parent:
            return jsonify({'error': 'Order not found'}), 404
        parent_tenant = parent[0] if parent[0] is not None else tenant_id

        conn.execute(
            text("""
                INSERT INTO t_ShopFloorTransactions (
                    TransactionID, ProductionOrderID, TransactionType, TransactionTime,
                    QualityStatus, Notes, OperatorID, CreatedBy, TenantID
                ) VALUES (
                    :tid, :oid, 'QualityCheck', :now, :result, :notes, :op, :user, :tenant_id
                )
            """),
            {
                'tid': str(uuid.uuid4()).upper(),
                'oid': order_id,
                'now': now,
                'result': result,
                'notes': notes,
                'op': current_user.get_id(),
                'user': current_user.get_id(),
                'tenant_id': parent_tenant
            }
        )

        if result == 'Fail':
            conn.execute(
                text("""
                    UPDATE t_ProductionOrder
                    SET QualityStatus = 'Failed'
                    WHERE ProductionOrderId = :oid
                """),
                {'oid': order_id}
            )
        else:
            conn.execute(
                text("""
                    UPDATE t_ProductionOrder
                    SET QualityStatus = 'Passed'
                    WHERE ProductionOrderId = :oid
                """),
                {'oid': order_id}
            )

    return jsonify({'message': f'Inspection result: {result}'})


@api_bp.route('/shop-floor/complete', methods=['POST'])
@login_required
def shop_floor_complete_job():
    """Complete a job on the shop floor."""
    data = request.get_json()
    order_id = data.get('orderId')
    final_qty = data.get('finalQuantity')
    notes = data.get('notes', '')
    tenant_id = _tenant_id()

    if not order_id:
        return jsonify({'error': 'Order ID required'}), 400

    today_key = int(datetime.now().strftime('%Y%m%d'))
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    engine = get_engine()
    with engine.begin() as conn:
        order = conn.execute(
            text("SELECT OrderQuantity, Status, TenantID FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()

        if not order:
            return jsonify({'error': 'Order not found'}), 404

        if order[1] != 'InProgress':
            return jsonify({'error': f'Cannot complete order in {order[1]} status'}), 400

        parent_tenant = order[2] if order[2] is not None else tenant_id

        if final_qty:
            conn.execute(
                text("""
                    UPDATE t_ProductionOrderDetail
                    SET ActualQuantity = :qty
                    WHERE ProductionOrderId = :oid
                """),
                {'oid': order_id, 'qty': final_qty}
            )

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'Completed',
                    ActualEndDateKey = :date
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id, 'date': today_key}
        )

        conn.execute(
            text("""
                INSERT INTO t_ShopFloorTransactions (
                    TransactionID, ProductionOrderID, TransactionType, TransactionTime,
                    Notes, OperatorID, CreatedBy, TenantID
                ) VALUES (
                    :tid, :oid, 'Complete', :now, :notes, :op, :user, :tenant_id
                )
            """),
            {
                'tid': str(uuid.uuid4()).upper(),
                'oid': order_id,
                'now': now,
                'notes': notes,
                'op': current_user.get_id(),
                'user': current_user.get_id(),
                'tenant_id': parent_tenant
            }
        )

    return jsonify({
        'message': f'Job {order_id} completed',
        'actualEndDateKey': today_key,
        'actualEndDateFormatted': format_date_key(today_key)
    })


# ============================================================================
# LOAD BOARD API ENDPOINTS (Page 22)
# ============================================================================

@api_bp.route('/load-board/data', methods=['GET'])
@login_required
def load_board_data():
    """Get load board data with Gantt chart information."""
    tenant_id = _tenant_id()
    workstation_id = request.args.get('workstation_id')
    date_from = request.args.get('date_from')
    date_to = request.args.get('date_to')

    engine = get_engine()

    params = {'tenant_id': tenant_id}
    conditions = ["(po.TenantID = :tenant_id OR :tenant_id = 0)"]

    if workstation_id:
        conditions.append("ps.WorkCenterID = :wc")
        params['wc'] = workstation_id

    if date_from:
        conditions.append("CAST(ps.ScheduledStartDateKey AS INT) >= :date_from")
        params['date_from'] = int(date_from)

    if date_to:
        conditions.append("CAST(ps.ScheduledEndDateKey AS INT) <= :date_to")
        params['date_to'] = int(date_to)

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT 
            ps.ScheduleID,
            ps.ProductionOrderID,
            po.ProductId,
            p.descEnglish as ProductName,
            p.descFarsi as ProductNameFarsi,
            ps.WorkCenterID,
            wc.Name as WorkCenterName,
            wc.NameLocal as WorkCenterNameLocal,
            ps.SequenceNumber,
            ps.ScheduledStartDateKey,
            ps.ScheduledEndDateKey,
            ps.ScheduledHours,
            ps.Status,
            po.Priority,
            ps.QualityStatus,
            ps.IsQualityCritical
        FROM t_ProductionSchedule ps
        JOIN t_ProductionOrder po ON ps.ProductionOrderID = po.ProductionOrderId
        LEFT JOIN t_Product p ON po.ProductId = p.ProductId
        LEFT JOIN t_WorkCenter wc ON ps.WorkCenterID = wc.WorkCenterID
        WHERE {where_clause}
        ORDER BY CAST(ps.ScheduledStartDateKey AS INT), ps.WorkCenterID, CAST(ps.SequenceNumber AS INT)
    """

    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()

    schedules = []
    lang = session.get('lang', 'en')
    for r in rows:
        product_name = r[3]
        if lang != 'en' and r[4] and str(r[4]).strip():
            product_name = r[4]

        wc_name = r[6] or r[5]
        if lang != 'en' and r[7] and str(r[7]).strip():
            wc_name = r[7]

        try:
            scheduled_hours = float(r[11] or 0)
        except (ValueError, TypeError):
            scheduled_hours = 0

        try:
            priority = int(r[13] or 2)
        except (ValueError, TypeError):
            priority = 2

        start_date_key = r[9]
        end_date_key = r[10]

        try:
            sdk = int(start_date_key) if start_date_key else None
        except (ValueError, TypeError):
            sdk = None
        try:
            edk = int(end_date_key) if end_date_key else None
        except (ValueError, TypeError):
            edk = None

        schedules.append({
            'id': r[0],
            'orderId': r[1],
            'productId': r[2],
            'productName': product_name,
            'workstationId': r[5],
            'workstationName': wc_name,
            'sequence': int(r[8]) if r[8] else 0,
            'startDateKey': sdk,
            'startDateFormatted': format_date_key(sdk) if sdk else '',
            'endDateKey': edk,
            'endDateFormatted': format_date_key(edk) if edk else '',
            'scheduledHours': scheduled_hours,
            'status': r[12] or 'Scheduled',
            'priority': priority,
            'qualityStatus': r[14] or 'Pending',
            'isQualityCritical': str(r[15]) == '1' if r[15] is not None else False
        })

    capacity_data = get_capacity_load(workstation_id, date_from, date_to, engine)

    return jsonify({
        'schedules': schedules,
        'capacity': capacity_data,
        'totalSchedules': len(schedules)
    })


def get_capacity_load(workstation_id, date_from, date_to, engine):
    """Calculate capacity load by workstation."""
    tenant_id = _tenant_id()

    params = {'tenant_id': tenant_id}
    conditions = ["(wc.TenantID = :tenant_id OR :tenant_id = 0)"]

    if workstation_id:
        conditions.append("wc.WorkCenterID = :wc")
        params['wc'] = workstation_id

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT 
            wc.WorkCenterID,
            wc.Name as WorkCenterName,
            wc.NameLocal as WorkCenterNameLocal,
            CAST(wc.CapacityHours AS DECIMAL(18,4)) as CapacityHours,
            CAST(COALESCE(SUM(CAST(ps.ScheduledHours AS DECIMAL(18,4))), 0) AS DECIMAL(18,4)) as TotalLoad,
            COUNT(ps.ScheduleID) as JobCount
        FROM t_WorkCenter wc
        LEFT JOIN t_ProductionSchedule ps ON wc.WorkCenterID = ps.WorkCenterID
        LEFT JOIN t_ProductionOrder po ON ps.ProductionOrderID = po.ProductionOrderId
        WHERE {where_clause}
        GROUP BY wc.WorkCenterID, wc.Name, wc.NameLocal, wc.CapacityHours
        ORDER BY wc.Name
    """

    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()

    lang = session.get('lang', 'en')
    capacity = []
    for r in rows:
        wc_name = r[1]
        if lang != 'en' and r[2] and str(r[2]).strip():
            wc_name = r[2]

        try:
            capacity_hours = float(r[3] or 160)
        except (ValueError, TypeError):
            capacity_hours = 160.0

        try:
            total_load = float(r[4] or 0)
        except (ValueError, TypeError):
            total_load = 0.0

        utilization = round((total_load / capacity_hours * 100), 1) if capacity_hours > 0 else 0

        if utilization > 100:
            status_color = 'danger'
        elif utilization > 80:
            status_color = 'warning'
        else:
            status_color = 'success'

        capacity.append({
            'workstationId': r[0],
            'workstationName': wc_name,
            'capacityHours': capacity_hours,
            'totalLoad': total_load,
            'jobCount': r[5] or 0,
            'utilization': utilization,
            'statusColor': status_color
        })

    return capacity


@api_bp.route('/load-board/stats', methods=['GET'])
@login_required
def load_board_stats():
    """Get load board KPI stats."""
    tenant_id = _tenant_id()
    workstation_id = request.args.get('workstation_id')

    engine = get_engine()
    params = {'tenant_id': tenant_id}
    conditions = ["(wc.TenantID = :tenant_id OR :tenant_id = 0)"]

    if workstation_id:
        conditions.append("wc.WorkCenterID = :wc")
        params['wc'] = workstation_id

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT 
            COUNT(DISTINCT wc.WorkCenterID) as total_workstations,
            CAST(COALESCE(SUM(CAST(wc.CapacityHours AS DECIMAL(18,4))), 0) AS DECIMAL(18,4)) as total_capacity,
            CAST(COALESCE(SUM(CAST(ps.ScheduledHours AS DECIMAL(18,4))), 0) AS DECIMAL(18,4)) as total_load,
            COUNT(ps.ScheduleID) as total_jobs
        FROM t_WorkCenter wc
        LEFT JOIN t_ProductionSchedule ps ON wc.WorkCenterID = ps.WorkCenterID
        WHERE {where_clause}
    """

    with engine.connect() as conn:
        row = conn.execute(text(sql), params).first()

    if not row:
        return jsonify({
            'totalWorkstations': 0,
            'totalCapacity': 0,
            'totalLoad': 0,
            'utilization': 0,
            'bottleneckCount': 0
        })

    try:
        total_capacity = float(row[1] or 0)
    except (ValueError, TypeError):
        total_capacity = 0

    try:
        total_load = float(row[2] or 0)
    except (ValueError, TypeError):
        total_load = 0

    utilization = round((total_load / total_capacity * 100), 1) if total_capacity > 0 else 0

    bottleneck_sql = f"""
        SELECT COUNT(*) as bottleneck_count
        FROM (
            SELECT 
                wc.WorkCenterID,
                CAST(COALESCE(SUM(CAST(ps.ScheduledHours AS DECIMAL(18,4))), 0) AS DECIMAL(18,4)) as TotalLoad,
                CAST(wc.CapacityHours AS DECIMAL(18,4)) as CapacityHours
            FROM t_WorkCenter wc
            LEFT JOIN t_ProductionSchedule ps ON wc.WorkCenterID = ps.WorkCenterID
            WHERE {where_clause}
            GROUP BY wc.WorkCenterID, wc.CapacityHours
            HAVING CAST(COALESCE(SUM(CAST(ps.ScheduledHours AS DECIMAL(18,4))), 0) AS DECIMAL(18,4)) > (CAST(wc.CapacityHours AS DECIMAL(18,4)) * 0.8)
        ) AS bottlenecks
    """

    with engine.connect() as conn:
        bottleneck_count = conn.execute(text(bottleneck_sql), params).scalar() or 0

    return jsonify({
        'totalWorkstations': row[0] or 0,
        'totalCapacity': total_capacity,
        'totalLoad': total_load,
        'utilization': utilization,
        'bottleneckCount': bottleneck_count
    })


@api_bp.route('/load-board/generate', methods=['POST'])
@login_required
def generate_load_board():
    """Generate load board data from production orders."""
    tenant_id = _tenant_id()
    engine = get_engine()
    today_sql = get_today_datekey_sql()

    with engine.begin() as conn:
        conn.execute(
            text("""
                DELETE FROM t_ProductionSchedule 
                WHERE ProductionOrderID IN (
                    SELECT ProductionOrderId FROM t_ProductionOrder 
                    WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                )
            """),
            {'tenant_id': tenant_id}
        )

        orders = conn.execute(
            text(f"""
                SELECT 
                    po.ProductionOrderId,
                    po.ProductId,
                    CAST(po.OrderQuantity AS DECIMAL(18,4)) as OrderQuantity,
                    CAST(po.Priority AS INT) as Priority,
                    COALESCE(po.ScheduleStartDateKey, {today_sql}) as ScheduleStartDateKey,
                    COALESCE(po.ScheduleEndDateKey, {today_sql} + 7) as ScheduleEndDateKey,
                    wcr.WorkCenterID,
                    CAST(wcr.OperationSequence AS INT) as OperationSequence,
                    CAST(wcr.SetupTimeHours AS DECIMAL(18,4)) as SetupTimeHours,
                    CAST(wcr.RunTimeHoursPerUnit AS DECIMAL(18,4)) as RunTimeHoursPerUnit
                FROM t_ProductionOrder po
                JOIN t_WorkCenterRouting wcr ON po.ProductId = wcr.ProductID
                WHERE (po.TenantID = :tenant_id OR :tenant_id = 0)
                  AND po.Status IN ('Released', 'InProgress')
                ORDER BY po.Priority, po.ScheduleStartDateKey
            """),
            {'tenant_id': tenant_id}
        ).fetchall()

        inserted_count = 0
        for r in orders:
            try:
                setup = float(r[8] or 0)
                run = float(r[9] or 0)
                qty = float(r[2] or 1)
                scheduled_hours = setup + (run * qty)
            except (ValueError, TypeError):
                scheduled_hours = 0

            conn.execute(
                text("""
                    INSERT INTO t_ProductionSchedule (
                        ScheduleID, ProductionOrderID, WorkCenterID, ProductID,
                        SequenceNumber, ScheduledStartDateKey, ScheduledEndDateKey,
                        ScheduledHours, Status
                    ) VALUES (
                        :sid, :order_id, :wc, :product_id,
                        :seq, :start, :end,
                        :hours, 'Scheduled'
                    )
                """),
                {
                    'sid': str(uuid.uuid4()).upper(),
                    'order_id': r[0],
                    'wc': r[6],
                    'product_id': r[1],
                    'seq': str(int(r[7]) if r[7] else 0),
                    'start': str(r[4]),
                    'end': str(r[5]),
                    'hours': str(scheduled_hours)
                }
            )
            inserted_count += 1

        if inserted_count > 0:
            capacity_data = conn.execute(
                text(f"""
                    SELECT 
                        wc.WorkCenterID,
                        CAST(COALESCE(SUM(CAST(ps.ScheduledHours AS DECIMAL(18,4))), 0) AS DECIMAL(18,4)) as TotalLoad,
                        CAST(wc.CapacityHours AS DECIMAL(18,4)) as CapacityHours
                    FROM t_WorkCenter wc
                    LEFT JOIN t_ProductionSchedule ps ON wc.WorkCenterID = ps.WorkCenterID
                    WHERE (wc.TenantID = :tenant_id OR :tenant_id = 0)
                    GROUP BY wc.WorkCenterID, wc.CapacityHours
                """),
                {'tenant_id': tenant_id}
            ).fetchall()

            for c in capacity_data:
                try:
                    total_load = float(c[1] or 0)
                    capacity_hours = float(c[2] or 160)
                except (ValueError, TypeError):
                    total_load = 0
                    capacity_hours = 160

                utilization = round((total_load / capacity_hours * 100), 1) if capacity_hours > 0 else 0

                today = int(datetime.now().strftime('%Y%m%d'))

                conn.execute(
                    text("""
                        MERGE INTO t_CapacityLoad AS target
                        USING (SELECT :wc AS WorkCenterID, :date AS DateKey) AS source
                        ON target.WorkCenterID = source.WorkCenterID AND target.DateKey = source.DateKey
                        WHEN MATCHED THEN
                            UPDATE SET TotalLoadHours = :load, AvailableCapacityHours = :capacity, 
                                       UtilizationPercent = :util, RunID = 'GENERATED'
                        WHEN NOT MATCHED THEN
                            INSERT (rowid, WorkCenterID, DateKey, TotalLoadHours, AvailableCapacityHours, UtilizationPercent, RunID)
                            VALUES (:rowid, :wc, :date, :load, :capacity, :util, 'GENERATED');
                    """),
                    {
                        'rowid': str(uuid.uuid4()).upper(),
                        'wc': c[0],
                        'date': str(today),
                        'load': str(total_load),
                        'capacity': str(capacity_hours),
                        'util': str(utilization)
                    }
                )

    return jsonify({
        'message': 'Load board generated successfully',
        'inserted': inserted_count
    })


@api_bp.route('/load-board/reschedule', methods=['POST'])
@login_required
def reschedule_job():
    """Reschedule a job on the load board."""
    data = request.get_json()
    schedule_id = data.get('scheduleId')
    new_start_date = data.get('newStartDate')
    new_end_date = data.get('newEndDate')
    new_workstation = data.get('newWorkstation')
    tenant_id = _tenant_id()

    if not schedule_id:
        return jsonify({'error': 'Schedule ID required'}), 400

    engine = get_engine()
    with engine.begin() as conn:
        # Verify schedule belongs to a tenant-scoped order
        existing = conn.execute(
            text("""
                SELECT 1 FROM t_ProductionSchedule ps
                JOIN t_ProductionOrder po ON ps.ProductionOrderID = po.ProductionOrderId
                WHERE ps.ScheduleID = :sid
                  AND (po.TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'sid': schedule_id, 'tenant_id': tenant_id}
        ).first()

        if not existing:
            return jsonify({'error': 'Schedule not found'}), 404

        updates = []
        params = {'sid': schedule_id}

        if new_start_date:
            updates.append("ScheduledStartDateKey = :start")
            params['start'] = str(int(new_start_date))

        if new_end_date:
            updates.append("ScheduledEndDateKey = :end")
            params['end'] = str(int(new_end_date))

        if new_workstation:
            updates.append("WorkCenterID = :wc")
            params['wc'] = new_workstation

        if updates:
            updates.append("ModifiedAt = :now")
            params['now'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            sql = f"UPDATE t_ProductionSchedule SET {', '.join(updates)} WHERE ScheduleID = :sid"
            conn.execute(text(sql), params)

    return jsonify({'message': 'Job rescheduled successfully'})


# ============================================================================
# MATERIAL PLANNING API ENDPOINTS (Page 23)
# ============================================================================

@api_bp.route('/material-planning/stats', methods=['GET'])
@login_required
def material_planning_stats():
    """Get KPI stats for material planning — tenant-scoped."""
    tenant_id = _tenant_id()
    run_id = request.args.get('run_id')

    engine = get_engine()
    latest_run = None
    with engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT TOP 1 PlanningNumber FROM t_PlanningRuns
                WHERE Status != 'Failed'
                  AND (TenantID = :tid OR :tid = 0)
                ORDER BY RunDate DESC
            """),
            {'tid': tenant_id}
        ).first()
        if row:
            latest_run = row[0]

    target_run = run_id or latest_run

    if not target_run:
        return jsonify({
            'requirements': 0,
            'plannedOrders': 0,
            'exceptions': 0,
            'shortages': 0
        })

    # If a specific run was requested, verify tenant access
    with engine.connect() as conn:
        owned = conn.execute(
            text("""
                SELECT 1 FROM t_PlanningRuns
                WHERE PlanningNumber = :run
                  AND (TenantID = :tid OR :tid = 0)
            """),
            {'run': target_run, 'tid': tenant_id}
        ).first()
        if not owned:
            return jsonify({'error': 'Run not found for this tenant'}), 404

        requirements = conn.execute(
            text("""
                SELECT COALESCE(SUM(CAST(NetRequirements AS DECIMAL(18,4))), 0)
                FROM t_MRPRunResults WHERE RunID = :run
            """), {'run': target_run}
        ).scalar() or 0

        planned_orders = conn.execute(
            text("""
                SELECT COALESCE(SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))), 0)
                FROM t_MRPRunResults WHERE RunID = :run
            """), {'run': target_run}
        ).scalar() or 0

        exceptions = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_MRPExceptions
                WHERE PlanningNumber = :run AND Status = 'Open'
            """), {'run': target_run}
        ).scalar() or 0

        shortages = conn.execute(
            text("""
                SELECT COALESCE(SUM(CAST(NetRequirements AS DECIMAL(18,4))), 0)
                FROM t_MRPRunResults
                WHERE RunID = :run AND CAST(NetRequirements AS DECIMAL(18,4)) > 0
            """), {'run': target_run}
        ).scalar() or 0

    return jsonify({
        'requirements': int(float(requirements)),
        'plannedOrders': int(float(planned_orders)),
        'exceptions': int(exceptions),
        'shortages': int(float(shortages))
    })


@api_bp.route('/material-planning/runs', methods=['GET'])
@login_required
def material_planning_runs():
    """Get list of MRP runs — tenant-scoped. Super Admin (0) sees all."""
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT
                    PlanningNumber,
                    RunDate,
                    Status,
                    CreatedBy,
                    Description,
                    PlanningHorizonDays,
                    PlanningStartDateKey,
                    PlanningEndDateKey,
                    IsSimulation,
                    TenantID,
                    BaselineRunID,
                    Mode
                FROM t_PlanningRuns
                WHERE (TenantID = :tid OR :tid = 0)
                ORDER BY RunDate DESC
            """),
            {'tid': tenant_id}
        ).fetchall()

    runs = []
    for r in rows:
        status_color = {
            'Completed': 'success',
            'Running': 'warning',
            'Failed': 'danger',
            'Pending': 'secondary',
            'Approved': 'primary'
        }.get(r[2], 'secondary')

        start_date_key = r[6]
        end_date_key = r[7]

        try:
            sdk = int(start_date_key) if start_date_key else None
        except (ValueError, TypeError):
            sdk = None
        try:
            edk = int(end_date_key) if end_date_key else None
        except (ValueError, TypeError):
            edk = None

        runs.append({
            'id': r[0],
            'date': r[1],
            'status': r[2],
            'statusColor': status_color,
            'createdBy': r[3],
            'description': r[4] or 'MRP Run',
            'horizon': r[5] or 90,
            'startDateKey': sdk,
            'startDateFormatted': format_date_key(sdk) if sdk else '',
            'endDateKey': edk,
            'endDateFormatted': format_date_key(edk) if edk else '',
            'isSimulation': (
                str(r[8]).strip().lower() in ('1', 'true') if r[8] is not None else False
            ) or str(r[11] or '').strip().lower() == 'simulation',
            'tenantId': r[9],
            'baselineRunId': r[10],
        })

    return jsonify(runs)


@api_bp.route('/material-planning/results', methods=['GET'])
@login_required
def material_planning_results():
    """Get MRP results for a specific run — tenant-scoped, uses current schema."""
    run_id = request.args.get('run_id')
    product = request.args.get('product')
    tenant_id = _tenant_id()

    if not run_id:
        return jsonify({'error': 'Run ID required'}), 400

    engine = get_engine()

    # Verify tenant owns the run (or user is Super Admin)
    with engine.connect() as conn:
        owned = conn.execute(
            text("""
                SELECT 1 FROM t_PlanningRuns
                WHERE PlanningNumber = :run
                  AND (TenantID = :tid OR :tid = 0)
            """), {'run': run_id, 'tid': tenant_id}
        ).first()
        if not owned:
            return jsonify({'error': 'Run not found for this tenant'}), 404

    params = {'run': run_id}
    conditions = ["r.RunID = :run"]
    if product:
        conditions.append("r.ProductID LIKE :product")
        params['product'] = f'%{product}%'

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT
            r.rowid,
            r.ProductID,
            r.DateKey,
            r.GrossRequirement,
            r.PlannedOrderReceipts,
            r.PlannedOrderReleases,
            r.ReleaseDateKey,
            r.OrderType,
            r.BOMLevel,
            r.SourceSOID,
            r.SourceProjectID,
            r.UnitPrice,
            r.Currency,
            r.FXRate,
            p.descEnglish,
            p.descFarsi,
            r.ProjectedOnHand,
            (SELECT STRING_AGG(CAST(pg2.SourceProjectID AS NVARCHAR(4000)), ',')
             FROM t_MRPPegging pg2
             WHERE pg2.RunID = r.RunID
               AND pg2.ProductID = r.ProductID
               AND pg2.DateKey = r.DateKey) AS ProjectIDs,
            (SELECT TOP 1 o.OpportunityName
             FROM t_Opportunity o
             WHERE o.OpportunityName IS NOT NULL
               AND o.OpportunityID IN (
                   SELECT pg3.SourceProjectID
                   FROM t_MRPPegging pg3
                   WHERE pg3.RunID = r.RunID
                     AND pg3.ProductID = r.ProductID
                     AND pg3.DateKey = r.DateKey
               )) AS ProjectName,
            (SELECT COUNT(*)
             FROM t_MRPExceptions e
             WHERE e.PlanningNumber = r.RunID
               AND e.ProductID = r.ProductID
               AND e.MessageType IN ('RescheduleIn','RescheduleOut',
                                     'CancelSuggested','ExpediteSuggested')) AS POActionCount,
            r.NetRequirements,
            /* __PROMOTED__ */
        FROM t_MRPRunResults r
        LEFT JOIN t_Product p ON r.ProductID = p.ProductId
        WHERE {where_clause}
        ORDER BY r.ProductID, r.DateKey
    """

    with engine.connect() as conn:
        # Promoted-to-order trace columns are added by manual SQL; tolerate
        # them being absent until that ALTER TABLE has been applied.
        has_promoted = False
        try:
            col_count = conn.execute(text("""
                SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME = 't_MRPRunResults'
                  AND COLUMN_NAME IN ('PromotedPONumber', 'PromotedMONumber', 'PromotedAt')
            """)).scalar()
            has_promoted = int(col_count or 0) == 3
        except Exception:
            has_promoted = False

        promoted_select = (
            "r.PromotedPONumber, r.PromotedMONumber, r.PromotedAt"
            if has_promoted else
            "CAST(NULL AS nvarchar(50)) AS PromotedPONumber, "
            "CAST(NULL AS nvarchar(50)) AS PromotedMONumber, "
            "CAST(NULL AS datetime2) AS PromotedAt"
        )
        sql = sql.replace('/* __PROMOTED__ */', promoted_select)
        rows = conn.execute(text(sql), params).fetchall()

    results = []
    for r in rows:
        gross = float(r[3] or 0)
        receipts = float(r[4] or 0)
        releases = float(r[5] or 0)
        release_key = r[6]

        try:
            dk_int = int(r[2]) if r[2] else None
        except (TypeError, ValueError):
            dk_int = None
        try:
            rel_int = int(release_key) if release_key else None
        except (TypeError, ValueError):
            rel_int = None

        status = 'Planned' if receipts > 0 else 'On Track'

        promoted_po = str(r[21]).strip() if r[21] is not None else None
        if not promoted_po:
            promoted_po = None
        promoted_mo = str(r[22]).strip() if r[22] is not None else None
        if not promoted_mo:
            promoted_mo = None

        # A planned order is firmed only when a real PO/MO has been created and
        # linked. IsFirmed alone does not count, so rows without a promoted
        # order keep the Firm action available.
        is_firm = bool(promoted_po or promoted_mo)

        results.append({
            'rowid': r[0],
            'productId': r[1],
            'dateKey': dk_int,
            'dateFormatted': format_date_key(dk_int) if dk_int else '',
            'releaseDateKey': rel_int,
            'releaseDateFormatted': format_date_key(rel_int) if rel_int else '',
            'grossRequirement': gross,
            'plannedOrderReceipts': receipts,
            'plannedOrderReleases': releases,
            'orderType': r[7] or 'Manufacturing',
            'bomLevel': r[8],
            'sourceSOID': r[9],
            'sourceProjectID': r[10],
            'unitPrice': float(r[11]) if r[11] is not None else None,
            'currency': r[12],
            'fxRate': float(r[13]) if r[13] is not None else None,
            'productName': r[14],
            'productNameLocal': r[15],
            'projectedOnHand': float(r[16]) if r[16] is not None else None,
            'projectId': r[17],
            'projectName': r[18],
            'poActionCount': int(r[19] or 0),
            'isFirm': is_firm,
            'netRequirements': float(r[20] or 0),
            'promotedPONumber': promoted_po,
            'promotedMONumber': promoted_mo,
            'promotedAt': r[23].isoformat() if hasattr(r[23], 'isoformat') else (str(r[23]) if r[23] else None),
            'status': status,
        })

    return jsonify({'runId': run_id, 'results': results, 'total': len(results)})


@api_bp.route('/supplier-part-lead-times', methods=['GET'])
@login_required
def list_supplier_part_lead_times():
    """Read-only list of supplier-specific lead times (t_SupplierPartLeadTime).

    Optional query filters: supplier_id, product_id. Tenant-scoped.
    The table is created by manual SQL; until then returns an empty list with
    migration_required=true.
    """
    tenant_id = _tenant_id()
    supplier_id = (request.args.get('supplier_id') or '').strip()
    product_id = (request.args.get('product_id') or '').strip()
    engine = get_engine()

    def _safe_int(value):
        if value is None:
            return None
        try:
            s = str(value).strip()
            return int(float(s)) if s else None
        except (TypeError, ValueError):
            return None

    with engine.connect() as conn:
        try:
            has_table = conn.execute(text("""
                SELECT 1 FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_NAME = 't_SupplierPartLeadTime'
            """)).first()
        except Exception:
            has_table = None

        if not has_table:
            return jsonify({
                'success': True,
                'items': [],
                'count': 0,
                'migration_required': True,
                'message': 'Run the manual CREATE TABLE SQL for t_SupplierPartLeadTime.',
            })

        params = {'tid': tenant_id}
        where = ["(l.TenantID = :tid OR :tid = 0)"]
        if supplier_id:
            where.append("l.SupplierID = :sid")
            params['sid'] = supplier_id
        if product_id:
            where.append("l.ProductID = :pid")
            params['pid'] = product_id

        rows = conn.execute(text(f"""
            SELECT l.SupplierPartLeadTimeID, l.SupplierID,
                   s.SupplierName, s.SupplierNameLocal,
                   l.ProductID, p.descEnglish AS ProductName,
                   p.descFarsi AS ProductNameLocal,
                   l.LeadTimeDays, l.IsDefault, l.EffectiveDateKey, l.TenantID,
                   p.ProcurementLeadTimeDays AS ProductLeadTimeRaw
            FROM t_SupplierPartLeadTime l
            LEFT JOIN t_Suppliers s ON s.SupplierID = l.SupplierID
            LEFT JOIN t_Product p ON p.ProductId = l.ProductID
            WHERE {' AND '.join(where)}
            ORDER BY l.ProductID, CAST(l.IsDefault AS INT) DESC,
                     l.EffectiveDateKey DESC, l.SupplierID
        """), params).mappings().all()

    items = [{
        'id': r['SupplierPartLeadTimeID'],
        'supplier_id': r['SupplierID'],
        'supplier_name': r['SupplierName'],
        'supplier_name_local': r['SupplierNameLocal'],
        'product_id': r['ProductID'],
        'product_name': r['ProductName'],
        'product_name_local': r['ProductNameLocal'],
        'lead_time_days': int(r['LeadTimeDays']) if r['LeadTimeDays'] is not None else None,
        'is_default': bool(r['IsDefault']),
        'effective_date_key': r['EffectiveDateKey'],
        'tenant_id': r['TenantID'],
        'product_lead_time_days': _safe_int(r['ProductLeadTimeRaw']),
    } for r in rows]

    return jsonify({'success': True, 'items': items, 'count': len(items)})




@api_bp.route('/material-planning/exceptions', methods=['GET'])
@login_required
def material_planning_exceptions():
    """Get MRP exceptions — tenant-scoped via parent run, not via product join."""
    run_id = request.args.get('run_id')
    status = request.args.get('status', 'Open')
    product = request.args.get('product')
    tenant_id = _tenant_id()

    engine = get_engine()
    params = {'status': status, 'tid': tenant_id}
    conditions = [
        "e.Status = :status",
        """(e.PlanningNumber IN (
            SELECT PlanningNumber FROM t_PlanningRuns
            WHERE TenantID = :tid OR :tid = 0
        ))""",
    ]

    if run_id:
        conditions.append("e.PlanningNumber = :run")
        params['run'] = run_id

    if product:
        conditions.append("e.ProductID LIKE :product")
        params['product'] = f'%{product}%'

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT
            e.PlanningNumber,
            e.ProductID,
            e.MessageType,
            e.Details,
            e.DateKey,
            e.Status,
            e.Priority,
            p.descEnglish
        FROM t_MRPExceptions e
        LEFT JOIN t_Product p ON e.ProductID = p.ProductId
        WHERE {where_clause}
        ORDER BY CAST(e.Priority AS INT) DESC, e.DateKey
    """

    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()

    exceptions = []
    for r in rows:
        try:
            pr = int(r[6]) if r[6] and str(r[6]).isdigit() else 3
        except (TypeError, ValueError):
            pr = 3
        priority_color = {1: 'danger', 2: 'warning', 3: 'info'}.get(pr, 'secondary')
        try:
            dk_int = int(r[4]) if r[4] else None
        except (TypeError, ValueError):
            dk_int = None
        exceptions.append({
            'planningNumber': r[0],
            'productId': r[1],
            'type': r[2],
            'details': r[3],
            'dateKey': dk_int,
            'dateFormatted': format_date_key(dk_int) if dk_int else '',
            'status': r[5],
            'priority': pr,
            'priorityColor': priority_color,
            'productName': r[7],
        })

    return jsonify(exceptions)




@api_bp.route('/material-planning/run', methods=['POST'])
@login_required
def run_mrp():
    """Start a new MRP run — writes TenantID from session."""
    data = request.get_json()
    planning_horizon = data.get('planningHorizonDays', 90)
    description = data.get('description', 'MRP Run')
    is_simulation = data.get('isSimulation', False)

    tenant_id = _tenant_id()

    # Super Admin (0) cannot run MRP against "all tenants" — must pick a tenant
    if tenant_id == 0:
        return jsonify({
            'error': 'Super Admin cannot run MRP. Switch to a specific tenant first.'
        }), 400

    today = datetime.now()
    planning_number = f"MRP-{today.strftime('%Y%m%d%H%M%S')}"
    today_key = int(today.strftime('%Y%m%d'))
    end_key = int((today + timedelta(days=int(planning_horizon))).strftime('%Y%m%d'))

    engine = get_engine()

    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO t_PlanningRuns (
                    PlanningNumber, RunDate, IsSimulation, Priority,
                    Description, PlanningHorizonDays,
                    PlanningStartDateKey, PlanningEndDateKey,
                    Status, CreatedBy, TenantID
                ) VALUES (
                    :pn, :date, :sim, '2',
                    :desc, :horizon,
                    :start, :end,
                    'Running', :user, :tenant_id
                )
            """),
            {
                'pn': planning_number,
                'date': today.strftime('%Y-%m-%d %H:%M:%S'),
                'sim': '1' if is_simulation else '0',
                'desc': description,
                'horizon': str(planning_horizon),
                'start': str(today_key),
                'end': str(end_key),
                'user': current_user.get_id(),
                'tenant_id': tenant_id,
            }
        )

    try:
        from app.services.mrp_service import run_mrp_async
        import threading

        forecast_scenario_id = data.get('forecast_scenario_id')

        params = {
            'planningHorizonDays': planning_horizon,
            'planningStartDateKey': today_key,
            'tenant_id': tenant_id,
            'isSimulation': bool(is_simulation),
            'description': description,
            'forecast_scenario_id': forecast_scenario_id,
        }

        thread = threading.Thread(
            target=run_mrp_async,
            args=(planning_number, params, engine)
        )
        thread.start()
    except Exception as e:
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE t_PlanningRuns SET Status = 'Failed' WHERE PlanningNumber = :pn"),
                {'pn': planning_number}
            )
        return jsonify({'error': str(e)}), 500

    return jsonify({
        'message': 'MRP run started',
        'planningNumber': planning_number,
        'startDateKey': today_key,
        'startDateFormatted': format_date_key(today_key)
    }), 202



# ============================================================================
# SQL YOU MUST RUN MANUALLY (do not run from application code)
# ----------------------------------------------------------------------------
# ALTER TABLE t_MRPRunResults
#     ADD PromotedPONumber nvarchar(50) NULL,
#         PromotedMONumber nvarchar(50) NULL,
#         PromotedAt       datetime2    NULL;
#
# firm_planned_order writes the created PO/MO ID into these columns. Until
# the ALTER TABLE is applied the trace update is skipped safely (logged) and
# firming still succeeds.
# ============================================================================

@api_bp.route('/material-planning/firm/<int:result_id>', methods=['POST'])
@login_required
def firm_planned_order(result_id):
    """Firm a planned order — tenant-verified, uses correct schema."""
    tenant_id = _tenant_id()

    if tenant_id == 0:
        return jsonify({
            'error': 'Super Admin cannot firm orders. Switch to a specific tenant first.'
        }), 400

    engine = get_engine()
    with engine.begin() as conn:
        row = conn.execute(
            text("""
                SELECT r.ProductID, r.DateKey, r.PlannedOrderReceipts, r.OrderType,
                       r.RunID
                FROM t_MRPRunResults r
                JOIN t_PlanningRuns pr ON pr.PlanningNumber = r.RunID
                WHERE r.rowid = :rid
                  AND pr.TenantID = :tid
            """),
            {'rid': result_id, 'tid': tenant_id}
        ).first()

        if not row:
            return jsonify({'error': 'Planned order not found for this tenant'}), 404

        try:
            conn.execute(
                text("""
                    UPDATE t_MRPRunResults
                    SET IsFirmed = '1'
                    WHERE rowid = :rid
                """),
                {'rid': result_id}
            )
        except Exception:
            pass

        product_id = row[0]
        date_key = row[1]
        qty = row[2]
        order_type = row[3]

        today_key = int(datetime.now().strftime('%Y%m%d'))
        order_id = str(uuid.uuid4()).upper()

        date_int = today_key
        try:
            if date_key:
                date_int = int(date_key)
        except (TypeError, ValueError):
            pass

        if order_type == 'Manufacturing':
            conn.execute(
                text("""
                    INSERT INTO t_ProductionOrder (
                        ProductionOrderId, ProductId, OrderQuantity, Status,
                        StartDateKey, EndDateKey, OrderSource, TenantID
                    ) VALUES (
                        :oid, :pid, :qty, 'Draft',
                        :today, :date, 'MRP', :tenant_id
                    )
                """),
                {
                    'oid': order_id,
                    'pid': product_id,
                    'qty': qty,
                    'today': today_key,
                    'date': date_int,
                    'tenant_id': tenant_id,
                }
            )
        else:
            po_id = str(uuid.uuid4()).upper()
            # t_PurchaseOrder is a compatibility view over
            # t_PurchaseOrderHeader + t_PurchaseOrderLine (not insertable), so
            # write the current header/line schema and use po_id as PONumber.
            conn.execute(
                text("""
                    INSERT INTO t_PurchaseOrderHeader (
                        POHeaderID, PONumber, OrderDateKey, Status,
                        SourceSystem, IsExternal, CreatedBy, UpdatedDate,
                        TenantID
                    ) VALUES (
                        :hid, :pnum, :odate, 'Draft',
                        'MRP', 0, :user, :now,
                        :tenant_id
                    )
                """),
                {
                    'hid': po_id,
                    'pnum': po_id,
                    'odate': today_key,
                    'user': current_user.get_id(),
                    'now': datetime.now(),
                    'tenant_id': tenant_id,
                }
            )
            conn.execute(
                text("""
                    INSERT INTO t_PurchaseOrderLine (
                        POLineID, POHeaderID, LineNumber, ProductID,
                        Quantity, UnitPrice, ReceivedQuantity,
                        ExpectedDeliveryDateKey, SourceSystem, IsExternal,
                        TenantID
                    ) VALUES (
                        :lid, :hid, 1, :pid,
                        :qty, 0, 0,
                        :edate, 'MRP', 0,
                        :tenant_id
                    )
                """),
                {
                    'lid': str(uuid.uuid4()).upper(),
                    'hid': po_id,
                    'pid': product_id,
                    'qty': qty,
                    'edate': date_int,
                    'tenant_id': tenant_id,
                }
            )
            order_id = po_id

        # --- Part 1C: fetch the current (possibly overridden) row ---
        final_row = conn.execute(
            text("""
                SELECT PlannedOrderReceipts, IsOverridden, OverrideReason
                FROM t_MRPRunResults WHERE rowid = :rid
            """),
            {'rid': result_id}
        ).first()

        final_qty = float(final_row[0] or 0) if final_row else 0
        was_overridden = bool(final_row[1]) if final_row and final_row[1] is not None else False
        override_reason = final_row[2] if final_row else None

    # --- Promoted-to-order trace: link the MRP result row to the PO/MO ---
    # Run in its own transaction so a missing column (manual SQL not applied
    # yet) never rolls back the order creation above.
    trace_column = 'PromotedMONumber' if order_type == 'Manufacturing' else 'PromotedPONumber'
    try:
        with engine.begin() as trace_conn:
            trace_conn.execute(
                text(f"""
                    UPDATE t_MRPRunResults
                    SET {trace_column} = :order_num,
                        PromotedAt = SYSUTCDATETIME()
                    WHERE rowid = :rid
                """),
                {'order_num': order_id, 'rid': result_id}
            )
    except Exception as trace_exc:
        current_app.logger.warning(
            'Promoted order trace update skipped (run the manual ALTER TABLE '
            'for PromotedPONumber/PromotedMONumber/PromotedAt): %s', trace_exc
        )

    return jsonify({
        'message': 'Planned order firmed',
        'orderId': order_id,
        'dueDateKey': date_int,
        'dueDateFormatted': format_date_key(date_int) if date_int else '',
        # --- Part 1C additions ---
        'was_overridden': was_overridden,
        'override_reason': override_reason,
        'final_qty': final_qty,
    })





@api_bp.route('/material-planning/planned-order/<int:rowid>/why', methods=['GET'])
@login_required
def planned_order_why(rowid):
    """Explain a planned order: demand sources, supply breakdown, netting, timing.
    Used by the drill-down modal on the Material Planning page."""
    from app.core.date_helpers import format_date
    import re

    tenant_id = _tenant_id()
    engine = get_engine()

    with engine.connect() as conn:
        # --- The planned order itself ---
        po = conn.execute(text("""
            SELECT r.rowid, r.RunID, r.ProductID, r.DateKey, r.ReleaseDateKey,
                   r.GrossRequirement, r.PlannedOrderReceipts, r.PlannedOrderReleases,
                   r.OrderType, r.Currency, r.UnitPrice, r.FXRate, r.BOMLevel,
                   r.SourceSOID, r.SourceProjectID,
                   r.IsOverridden, r.OverrideReason, r.OverriddenBy, r.OverriddenAt,
                   p.descEnglish AS ProductName, p.descFarsi AS ProductNameLocal,
                   p.ProcurementType, p.ProcurementLeadTimeDays,
                   p.MinOrderQty, p.BatchSize, p.SafetyStock
            FROM t_MRPRunResults r
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.rowid = :rid
        """), {'rid': rowid}).mappings().first()

        if not po:
            return jsonify({'error': 'Planned order not found'}), 404

        run_id = po['RunID']
        product_id = po['ProductID']
        date_key = po['DateKey']

        # --- Verify tenant owns the run ---
        owned = conn.execute(text("""
            SELECT 1 FROM t_PlanningRuns
            WHERE PlanningNumber = :rid AND (TenantID = :tid OR :tid = 0)
        """), {'rid': run_id, 'tid': tenant_id}).first()
        if not owned:
            return jsonify({'error': 'Run not found for this tenant'}), 404

        # --- Projected On-Hand timeline across the run ---
        poh_rows = conn.execute(text("""
            SELECT DateKey, ProjectedOnHand
            FROM t_MRPRunResults
            WHERE RunID = :rid AND ProductID = :pid
              AND DateKey IS NOT NULL
            ORDER BY TRY_CAST(DateKey AS int) ASC
        """), {'rid': run_id, 'pid': product_id}).mappings().all()
        poh_timeline = []
        for r in poh_rows:
            try:
                dk = int(str(r['DateKey']).strip())
            except (TypeError, ValueError):
                continue
            try:
                poh_val = float(r['ProjectedOnHand'] or 0)
            except (TypeError, ValueError):
                poh_val = 0.0
            poh_timeline.append({
                'date_key': dk,
                'date_label_en': format_date(dk, calendar='gregorian'),
                'date_label_fa': format_date(dk, calendar='persian'),
                'poh': poh_val,
            })

        # --- Demand sources (from pegging) ---
        pegs = conn.execute(text("""
            SELECT SourceSOID, SourceProjectID, Quantity, BOMLevel
            FROM t_MRPPegging
            WHERE RunID = :rid AND ProductID = :pid AND DateKey = :dk
        """), {'rid': run_id, 'pid': product_id, 'dk': date_key}).mappings().all()

        demand_sources = []
        for p in pegs:
            so_info = {}
            if p['SourceSOID']:
                so = conn.execute(text("""
                    SELECT TOP 1 SONumber, CustomerRef, PriorityRating, DeliveryDateKey
                    FROM stg_Rahkaran_SalesOrder WHERE SONumber = :so
                """), {'so': p['SourceSOID']}).mappings().first()
                if so:
                    so_info = dict(so)
                    if so_info.get('DeliveryDateKey'):
                        so_info['delivery_date_key'] = so_info['DeliveryDateKey']
                        so_info['delivery_date_formatted'] = format_date(so_info['DeliveryDateKey'])
            proj_info = {}
            if p['SourceProjectID']:
                proj = conn.execute(text("""
                    SELECT TOP 1 OpportunityID, OpportunityName, Stage,
                           TRY_CAST(Probability AS INT) AS Probability,
                           ExpectedCloseDateKey
                    FROM t_Opportunity WHERE OpportunityID = :proj
                """), {'proj': p['SourceProjectID']}).mappings().first()
                if proj:
                    proj_info = dict(proj)
            demand_sources.append({
                'source_so_id': p['SourceSOID'],
                'source_project_id': p['SourceProjectID'],
                'quantity': float(p['Quantity'] or 0),
                'bom_level': p['BOMLevel'],
                'so': so_info or None,
                'opportunity': proj_info or None,
            })

        if not demand_sources and (po['SourceSOID'] or po['SourceProjectID']):
            demand_sources.append({
                'source_so_id': po['SourceSOID'],
                'source_project_id': po['SourceProjectID'],
                'quantity': float(po['PlannedOrderReceipts'] or 0),
                'bom_level': po['BOMLevel'] or 0,
                'so': None,
                'opportunity': None,
            })

        # --- Supply breakdown ---
        supply = {'on_hand': [], 'open_pos': [], 'production_orders': []}

        try:
            onhand_rows = conn.execute(text("""
                SELECT inv.WarehouseRef AS WarehouseID, inv.AvailableQty,
                       w.Name AS WarehouseName
                FROM stg_Rahkaran_Inventory inv
                LEFT JOIN t_Warehouses w ON w.WarehouseID = inv.WarehouseRef
                WHERE inv.PartRef = :pid AND inv.TenantID = :tid AND inv.AvailableQty > 0
            """), {'pid': product_id, 'tid': tenant_id}).mappings().all()
        except Exception:
            onhand_rows = conn.execute(text("""
                SELECT ioh.WarehouseID, SUM(CAST(ioh.Qty AS DECIMAL(18,4))) AS AvailableQty,
                       w.Name AS WarehouseName
                FROM t_InventoryOnHand ioh
                LEFT JOIN t_Warehouses w ON w.WarehouseID = ioh.WarehouseID
                WHERE ioh.ProductID = :pid AND (ioh.TenantID = :tid OR :tid = 0)
                GROUP BY ioh.WarehouseID, w.Name
            """), {'pid': product_id, 'tid': tenant_id}).mappings().all()
        for r in onhand_rows:
            supply['on_hand'].append({
                'warehouse_id': r['WarehouseID'],
                'warehouse_name': r['WarehouseName'],
                'qty': float(r['AvailableQty'] or 0),
            })

        try:
            po_rows = conn.execute(text("""
                SELECT PONumber, SupplierRef, SupplierName, QtyOpen, UnitPrice,
                       CurrencyRef, ExpectedDateKey, OrderDateKey, Status
                FROM stg_Rahkaran_PurchaseOrder
                WHERE PartRef = :pid AND TenantID = :tid
                  AND QtyOpen > 0 AND Status IN ('Open','Approved')
                  AND ExpectedDateKey IS NOT NULL
            """), {'pid': product_id, 'tid': tenant_id}).mappings().all()
        except Exception:
            po_rows = []
        for r in po_rows:
            supply['open_pos'].append({
                'po_number': r['PONumber'],
                'supplier_id': r['SupplierRef'],
                'supplier_name': r['SupplierName'],
                'qty': float(r['QtyOpen'] or 0),
                'unit_price': float(r['UnitPrice']) if r['UnitPrice'] is not None else None,
                'currency': r['CurrencyRef'],
                'expected_date_key': r['ExpectedDateKey'],
                'expected_date_formatted': format_date(r['ExpectedDateKey']) if r['ExpectedDateKey'] else '',
                'order_date_key': r['OrderDateKey'],
                'order_date_formatted': format_date(r['OrderDateKey']) if r['OrderDateKey'] else '',
                'status': r['Status'],
            })

        try:
            mo_rows = conn.execute(text("""
                SELECT ProductionOrderId, Status, OrderQuantity, StartDateKey, EndDateKey
                FROM t_ProductionOrder
                WHERE ProductId = :pid AND (TenantID = :tid OR :tid = 0)
                  AND Status IN ('Released','InProgress')
                  AND EndDateKey IS NOT NULL
            """), {'pid': product_id, 'tid': tenant_id}).mappings().all()
        except Exception:
            mo_rows = []
        for r in mo_rows:
            supply['production_orders'].append({
                'production_order_id': r['ProductionOrderId'],
                'status': r['Status'],
                'qty': float(r['OrderQuantity'] or 0),
                'start_date_key': r['StartDateKey'],
                'start_date_formatted': format_date(r['StartDateKey']) if r['StartDateKey'] else '',
                'end_date_key': r['EndDateKey'],
                'end_date_formatted': format_date(r['EndDateKey']) if r['EndDateKey'] else '',
            })

        # --- Related exceptions ---
        exceptions = conn.execute(text("""
            SELECT MessageType, Details, Priority, DateKey
            FROM t_MRPExceptions
            WHERE PlanningNumber = :rid AND ProductID = :pid
              AND (DateKey = :dk OR DateKey IS NULL)
            ORDER BY Priority
        """), {'rid': run_id, 'pid': product_id, 'dk': date_key}).mappings().all()

        po_action_types = ('RescheduleIn', 'RescheduleOut',
                           'CancelSuggested', 'ExpediteSuggested')

        def _build_exception(e):
            details = e['Details'] or ''
            m = re.search(r'Shortage of\s+([0-9]+(?:\.[0-9]+)?)\s+units', details, re.IGNORECASE)
            item = {
                'type': e['MessageType'],
                'details': e['Details'],
                'priority': e['Priority'],
                'date_key': e['DateKey'],
                'date_formatted': format_date(e['DateKey']) if e['DateKey'] else '',
                'quantity': float(m.group(1)) if m else None,
            }
            # PO-action exceptions carry a structured JSON payload in Details.
            if e['MessageType'] in po_action_types and details.strip().startswith('{'):
                try:
                    item['meta'] = json.loads(details)
                except Exception:
                    item['meta'] = None
            return item

        exception_list = []
        seen_exceptions = set()
        for e in exceptions:
            exception_list.append(_build_exception(e))
            seen_exceptions.add((e['MessageType'], e['Details'], e['DateKey']))

        # PO actions may be recorded against a different date key (for example a
        # cancel suggestion for a product with no planned order), so also surface
        # product-level PO actions for this run.
        po_action_rows = conn.execute(text("""
            SELECT MessageType, Details, Priority, DateKey
            FROM t_MRPExceptions
            WHERE PlanningNumber = :rid AND ProductID = :pid
              AND MessageType IN ('RescheduleIn','RescheduleOut',
                                  'CancelSuggested','ExpediteSuggested')
            ORDER BY Priority
        """), {'rid': run_id, 'pid': product_id}).mappings().all()
        for e in po_action_rows:
            key = (e['MessageType'], e['Details'], e['DateKey'])
            if key in seen_exceptions:
                continue
            exception_list.append(_build_exception(e))
            seen_exceptions.add(key)

    total_onhand = sum(x['qty'] for x in supply['on_hand'])
    total_po_qty = sum(x['qty'] for x in supply['open_pos'])
    total_mo_qty = sum(x['qty'] for x in supply['production_orders'])
    gross = float(po['GrossRequirement'] or 0)
    receipt = float(po['PlannedOrderReceipts'] or 0)
    safety = float(po['SafetyStock'] or 0) if po['SafetyStock'] is not None else 0.0

    lead_days = int(po['ProcurementLeadTimeDays'] or 0)
    release_key = po['ReleaseDateKey']
    receipt_key = date_key

    netting = {
        'gross_demand': gross,
        'on_hand': total_onhand,
        'scheduled_receipts_po': total_po_qty,
        'scheduled_receipts_mo': total_mo_qty,
        'safety_stock': safety,
        'net_requirement': max(0, gross - total_onhand - total_po_qty - total_mo_qty + safety),
        'planned_order_receipts': receipt,
    }

    return jsonify({
        'success': True,
        'planned_order': {
            'rowid': po['rowid'],
            'run_id': run_id,
            'product_id': product_id,
            'product_name': po['ProductName'] or product_id,
            'product_name_local': po['ProductNameLocal'],
            'receipt_date_key': receipt_key,
            'receipt_date_formatted': format_date(receipt_key) if receipt_key else '',
            'release_date_key': release_key,
            'release_date_formatted': format_date(release_key) if release_key else '',
            'order_type': po['OrderType'],
            'gross_requirement': gross,
            'planned_order_receipts': receipt,
            'planned_order_releases': float(po['PlannedOrderReleases'] or 0),
            'currency': po['Currency'],
            'unit_price': float(po['UnitPrice']) if po['UnitPrice'] is not None else None,
            'fx_rate': float(po['FXRate']) if po['FXRate'] is not None else None,
            'bom_level': po['BOMLevel'],
            'lead_days': lead_days,
            'min_order_qty': float(po['MinOrderQty']) if po['MinOrderQty'] is not None else None,
            'batch_size': float(po['BatchSize']) if po['BatchSize'] is not None else None,
            'safety_stock': safety,
            'procurement_type': po['ProcurementType'],
            # --- Override fields (Part 1C) ---
            'is_overridden': bool(po['IsOverridden']) if po.get('IsOverridden') is not None else False,
            'override_reason': po.get('OverrideReason'),
            'overridden_by': po.get('OverriddenBy'),
            'overridden_at': po['OverriddenAt'].isoformat() if po.get('OverriddenAt') else None,
        },
        'demand_sources': demand_sources,
        'supply': supply,
        'netting': netting,
        'exceptions': exception_list,
        'poh_timeline': poh_timeline,
    })




@api_bp.route('/material-planning/planned-order/<int:rowid>/bom-tree', methods=['GET'])
@login_required
def planned_order_bom_tree(rowid):
    """Return the cascaded BOM tree for a planned order row.

    t_BOM has two nvarchar date columns (EffectivityDateKey and EffectiveDateKey);
    a row is effective when both populated columns are on/before today.
    """
    tenant_id = _tenant_id()
    today = datetime.now().strftime('%Y%m%d')
    lang = session.get('lang', 'en')
    engine = get_engine()

    def _to_float(value, default=0.0):
        if value is None:
            return default
        try:
            text_value = str(value).strip()
            if not text_value:
                return default
            return float(text_value)
        except (TypeError, ValueError):
            return default

    def _to_int(value, default=0):
        if value is None:
            return default
        try:
            text_value = str(value).strip()
            if not text_value:
                return default
            return int(float(text_value))
        except (TypeError, ValueError):
            return default

    def _procurement_type(raw):
        """Mirror MRPEngine._get_parameters_map: Purchased/Buy/Buyed/External → 'Purchase', else 'Manufacturing'."""
        s = (raw or '').strip().lower()
        return 'Purchase' if s in ('purchased', 'buy', 'buyed', 'external') else 'Manufacturing'

    with engine.connect() as conn:
        po = conn.execute(text("""
            SELECT r.rowid, r.RunID, r.ProductID, r.DateKey, r.ReleaseDateKey,
                   r.GrossRequirement, r.PlannedOrderReceipts, r.OrderType, r.BOMLevel,
                   p.descEnglish AS ProductName, p.descFarsi AS ProductNameLocal
            FROM t_MRPRunResults r
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.rowid = :rid
        """), {'rid': rowid}).mappings().first()

        if not po:
            return jsonify({'error': 'Planned order not found'}), 404

        run_id = po['RunID']
        product_id = po['ProductID']

        owned = conn.execute(text("""
            SELECT 1 FROM t_PlanningRuns
            WHERE PlanningNumber = :rid AND (TenantID = :tid OR :tid = 0)
        """), {'rid': run_id, 'tid': tenant_id}).first()
        if not owned:
            return jsonify({'error': 'Run not found for this tenant'}), 404

        # Probe t_BOM for a TenantID column so the tenant predicate is only
        # added when the column actually exists (avoids 500 on older schemas).
        try:
            bom_cols = {r[0] for r in conn.execute(text("""
                SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME = 't_BOM'
            """)).fetchall()}
        except Exception:
            bom_cols = set()
        bom_has_tenant = 'TenantID' in bom_cols

        def _onhand_for(prod_id):
            """Current on-hand qty for a component (fallback to 0 on any error)."""
            try:
                v = conn.execute(text("""
                    SELECT ISNULL(SUM(CAST(Qty AS DECIMAL(18,4))), 0)
                    FROM t_InventoryOnHand
                    WHERE ProductID = :pid AND (TenantID = :tid OR :tid = 0)
                """), {'pid': prod_id, 'tid': tenant_id}).scalar()
                return float(v or 0)
            except Exception:
                try:
                    v = conn.execute(text("""
                        SELECT ISNULL(SUM(CAST(Qty AS DECIMAL(18,4))), 0)
                        FROM t_InventoryOnHand WHERE ProductID = :pid
                    """), {'pid': prod_id}).scalar()
                    return float(v or 0)
                except Exception:
                    return 0.0

        stats = {'node_count': 0, 'max_depth': 0, 'cycles': 0}

        def build_children(parent_id, parent_qty, depth, visited):
            if depth >= 12:
                return []

            tenant_clause = "AND (b.TenantID = :tid OR :tid = 0)" if bom_has_tenant else ""
            sql = f"""
                SELECT b.BOMId, b.ComponentProductID, b.Quantity, b.ScrapFactor,
                       b.BOMLevel, b.EffectiveDateKey, b.EffectivityDateKey,
                       b.ObsoleteDateKey,
                       p.descEnglish AS ComponentName, p.descFarsi AS ComponentNameLocal,
                       p.ProcurementType AS ComponentProcurementType
                FROM t_BOM b
                LEFT JOIN t_Product p ON p.ProductId = b.ComponentProductID
                WHERE b.ParentProductID = :parent_id
                  AND (b.IsActive = '1' OR b.IsActive IS NULL)
                  AND (b.EffectivityDateKey IS NULL OR b.EffectivityDateKey <= :today)
                  AND (b.EffectiveDateKey IS NULL OR b.EffectiveDateKey <= :today)
                  AND (b.ObsoleteDateKey IS NULL OR b.ObsoleteDateKey = '' OR b.ObsoleteDateKey > :today)
                  {tenant_clause}
                ORDER BY COALESCE(TRY_CAST(b.BOMLevel AS INT), 0), b.BOMId
            """
            qparams = {'parent_id': parent_id, 'today': today}
            if bom_has_tenant:
                qparams['tid'] = tenant_id
            rows = conn.execute(text(sql), qparams).mappings().all()

            nodes = []
            for row in rows:
                try:
                    bom_level = int(row['BOMLevel'] or 0)
                except (TypeError, ValueError):
                    bom_level = 0
                if bom_level >= 12:
                    continue

                comp_id = row['ComponentProductID']
                qty = _to_float(row['Quantity'], 0.0)
                scrap = _to_float(row['ScrapFactor'], 0.0)
                req_qty = parent_qty * qty * (1.0 + scrap / 100.0)

                name_en = row['ComponentName'] or comp_id
                name_local = row['ComponentNameLocal'] or name_en
                display_name = name_local if lang == 'fa' else name_en

                stats['node_count'] += 1
                if depth + 1 > stats['max_depth']:
                    stats['max_depth'] = depth + 1

                if comp_id in visited:
                    stats['cycles'] += 1
                    children = []
                else:
                    children = build_children(comp_id, req_qty, depth + 1, visited | {comp_id})

                onhand = _onhand_for(comp_id)
                shortage_flag = req_qty > onhand + 1e-9

                nodes.append({
                    'bom_id': row['BOMId'],
                    'component_id': comp_id,
                    'product_id': comp_id,
                    'name': display_name,
                    'product_name': display_name,
                    'product_name_en': name_en,
                    'product_name_local': name_local,
                    'quantity': qty,
                    'required_quantity': req_qty,
                    # The JS `_renderBomTree` reads `planned_quantity` for the
                    # qty label. Mirror required_quantity into that field.
                    'planned_quantity': req_qty,
                    'scrap_factor': scrap,
                    'bom_level': bom_level,
                    'level': bom_level if bom_level > 0 else depth + 1,
                    'effectivity_date': row['EffectivityDateKey'],
                    'effective_date': row['EffectiveDateKey'],
                    'obsolete_date': row['ObsoleteDateKey'],
                    'order_type': _procurement_type(row['ComponentProcurementType']),
                    'shortage_flag': shortage_flag,
                    'estimated': False,
                    'children': children,
                })
            return nodes

        root_name_en = po['ProductName'] or product_id
        root_name_local = po['ProductNameLocal'] or root_name_en
        root_display = root_name_local if lang == 'fa' else root_name_en
        root_qty = _to_float(po['PlannedOrderReceipts'], 0.0) or _to_float(po['GrossRequirement'], 1.0) or 1.0
        root_children = build_children(product_id, root_qty, 0, {product_id})

        root_onhand = _onhand_for(product_id)
        root_shortage = root_qty > root_onhand + 1e-9

        root_node = {
            'component_id': product_id,
            'product_id': product_id,
            'name': root_display,
            'product_name': root_display,
            'product_name_en': root_name_en,
            'product_name_local': root_name_local,
            'quantity': root_qty,
            'required_quantity': root_qty,
            'planned_quantity': root_qty,
            'scrap_factor': 0.0,
            'bom_level': 0,
            'level': 0,
            'order_type': po['OrderType'],
            'shortage_flag': root_shortage,
            'estimated': False,
            'children': root_children,
        }

        return jsonify({
            'success': True,
            'planned_order': {
                'rowid': po['rowid'],
                'run_id': run_id,
                'product_id': product_id,
                'product_name': root_name_en,
                'product_name_local': root_name_local,
                'date_key': po['DateKey'],
                'release_date_key': po['ReleaseDateKey'],
                'order_type': po['OrderType'],
                'gross_requirement': _to_float(po['GrossRequirement'], 0.0),
                'planned_order_receipts': _to_float(po['PlannedOrderReceipts'], 0.0),
                'bom_level': _to_int(po['BOMLevel'], 0),
            },
            'tree': {
                'root': root_node,
                'max_depth': stats['max_depth'],
                'node_count': stats['node_count'],
                'cycles_skipped': stats['cycles'],
            },
        })

# ============================================================================
# SCENARIO ANALYSIS — compare two MRP runs (baseline vs simulation)
# ============================================================================

@api_bp.route('/scenario-analysis/compare-runs', methods=['GET'])
@login_required
def scenario_compare_runs():
    """Compare two MRP runs — baseline vs simulation.
    Query: ?base_run_id=BASE-001&sim_run_id=SIM-...
    Returns: KPI deltas, item deltas, monthly cash deltas, exception deltas.
    """
    from app.core.date_helpers import format_date

    base_id = request.args.get('base_run_id', '').strip()
    sim_id = request.args.get('sim_run_id', '').strip()
    tenant_id = _tenant_id()

    if not base_id or not sim_id:
        return jsonify({'error': 'base_run_id and sim_run_id are required'}), 400

    engine = get_engine()
    with engine.connect() as conn:
        # Validate both runs exist and belong to this tenant
        for rid in (base_id, sim_id):
            owned = conn.execute(text("""
                SELECT 1 FROM t_PlanningRuns
                WHERE PlanningNumber = :rid AND (TenantID = :tid OR :tid = 0)
            """), {'rid': rid, 'tid': tenant_id}).first()
            if not owned:
                return jsonify({'error': f'Run {rid} not found for this tenant'}), 404

        # ---- KPI per run ----
        def run_kpis(rid):
            row = conn.execute(text("""
                SELECT
                    SUM(CASE WHEN h.Status NOT IN ('Closed','Canceled','Cancelled')
                             THEN fx_order.ConvertedAmount ELSE 0 END) AS committed_open,
                    SUM(CASE WHEN h.Status NOT IN ('Closed','Canceled','Cancelled')
                             THEN fx_today.ConvertedAmount ELSE 0 END) AS current_open,
                    SUM(fx_order.ConvertedAmount) AS committed_all,
                    COUNT(*) AS po_count
                FROM dbo.v_PurchaseOrdersUnified h
                OUTER APPLY (
                    SELECT
                        CASE WHEN h.Currency = 'IRR' OR h.Currency IS NULL
                             THEN ISNULL(CAST(h.TotalAmount AS DECIMAL(38,4)), 0)
                             ELSE ISNULL(CAST(h.TotalAmount AS DECIMAL(38,4)), 0) *
                                  ISNULL(CAST((SELECT TOP 1 RateToIRR FROM dbo.stg_Rahkaran_CurrencyRate
                                               WHERE CurrencyRef = h.Currency
                                                 AND RateDateKey <= ISNULL(h.OrderDateKey, :today)
                                                 AND TenantID = h.TenantID
                                               ORDER BY RateDateKey DESC) AS DECIMAL(38,6)), 1)
                        END AS ConvertedAmount
                ) fx_order
                OUTER APPLY (
                    SELECT
                        CASE WHEN h.Currency = 'IRR' OR h.Currency IS NULL
                             THEN ISNULL(CAST(h.TotalAmount AS DECIMAL(38,4)), 0)
                             ELSE ISNULL(CAST(h.TotalAmount AS DECIMAL(38,4)), 0) *
                                  ISNULL(CAST((SELECT TOP 1 RateToIRR FROM dbo.stg_Rahkaran_CurrencyRate
                                               WHERE CurrencyRef = h.Currency
                                                 AND RateDateKey <= :today
                                                 AND TenantID = h.TenantID
                                               ORDER BY RateDateKey DESC) AS DECIMAL(38,6)), 1)
                        END AS ConvertedAmount
                ) fx_today
                WHERE (h.TenantID = :tid OR :tid = 0)
            """), {'tid': tenant_id, 'today': int(datetime.now().strftime('%Y%m%d'))}).mappings().first()
            # NOTE: the above reads from PurchaseOrders table — not per-run.
            # For per-run view we use t_MRPRunResults below instead.
            return row

        # ---- Use t_MRPRunResults for per-run planned demand ----
        def results_summary(rid):
            row = conn.execute(text("""
                SELECT
                    COUNT(*) AS planned_orders,
                    SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))) AS total_qty,
                    SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))
                        * ISNULL(CAST(UnitPrice AS DECIMAL(18,4)), 0)
                        * ISNULL(CAST(FXRate AS DECIMAL(18,6)), 1)) AS total_spend_irr
                FROM t_MRPRunResults
                WHERE RunID = :rid AND OrderType = 'Purchase'
            """), {'rid': rid}).mappings().first()
            return {
                'planned_orders': int(row['planned_orders'] or 0),
                'total_qty': float(row['total_qty'] or 0),
                'total_spend_irr': float(row['total_spend_irr'] or 0),
            }

        base_summary = results_summary(base_id)
        sim_summary = results_summary(sim_id)

        # ---- Item-level deltas (full outer join on ProductID) ----
        item_rows = conn.execute(text("""
            WITH base AS (
                SELECT ProductID,
                       SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))) AS qty,
                       SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))
                           * ISNULL(CAST(UnitPrice AS DECIMAL(18,4)), 0)
                           * ISNULL(CAST(FXRate AS DECIMAL(18,6)), 1)) AS spend_irr
                FROM t_MRPRunResults
                WHERE RunID = :base AND OrderType = 'Purchase'
                GROUP BY ProductID
            ),
            sim AS (
                SELECT ProductID,
                       SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))) AS qty,
                       SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))
                           * ISNULL(CAST(UnitPrice AS DECIMAL(18,4)), 0)
                           * ISNULL(CAST(FXRate AS DECIMAL(18,6)), 1)) AS spend_irr
                FROM t_MRPRunResults
                WHERE RunID = :sim AND OrderType = 'Purchase'
                GROUP BY ProductID
            )
            SELECT COALESCE(b.ProductID, s.ProductID) AS ProductID,
                   ISNULL(p.descEnglish, COALESCE(b.ProductID, s.ProductID)) AS ProductName,
                   ISNULL(p.descFarsi, COALESCE(b.ProductID, s.ProductID))   AS ProductNameLocal,
                   ISNULL(b.qty, 0) AS base_qty,
                   ISNULL(s.qty, 0) AS sim_qty,
                   ISNULL(b.spend_irr, 0) AS base_spend,
                   ISNULL(s.spend_irr, 0) AS sim_spend
            FROM base b
            FULL OUTER JOIN sim s ON b.ProductID = s.ProductID
            LEFT JOIN t_Product p ON p.ProductId = COALESCE(b.ProductID, s.ProductID)
            ORDER BY ABS(ISNULL(s.spend_irr, 0) - ISNULL(b.spend_irr, 0)) DESC
        """), {'base': base_id, 'sim': sim_id}).mappings().all()

        item_deltas = []
        for r in item_rows:
            base_q = float(r['base_qty'] or 0)
            sim_q = float(r['sim_qty'] or 0)
            base_v = float(r['base_spend'] or 0)
            sim_v = float(r['sim_spend'] or 0)
            if abs(sim_q - base_q) < 0.0001 and abs(sim_v - base_v) < 1:
                continue
            item_deltas.append({
                'product_id': r['ProductID'],
                'product_name': r['ProductName'],
                'product_name_local': r['ProductNameLocal'],
                'base_qty': base_q,
                'sim_qty': sim_q,
                'delta_qty': sim_q - base_q,
                'base_spend_irr': base_v,
                'sim_spend_irr': sim_v,
                'delta_spend_irr': sim_v - base_v,
            })

        # ---- Monthly cash-flow delta (by ReleaseDateKey) ----
        month_rows = conn.execute(text("""
            WITH base AS (
                SELECT CONVERT(date, CAST(ReleaseDateKey AS varchar(8)), 112) AS d,
                       SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))
                           * ISNULL(CAST(UnitPrice AS DECIMAL(18,4)), 0)
                           * ISNULL(CAST(FXRate AS DECIMAL(18,6)), 1)) AS spend_irr
                FROM t_MRPRunResults
                WHERE RunID = :base AND OrderType = 'Purchase'
                  AND ReleaseDateKey IS NOT NULL
                GROUP BY CONVERT(date, CAST(ReleaseDateKey AS varchar(8)), 112)
            ),
            sim AS (
                SELECT CONVERT(date, CAST(ReleaseDateKey AS varchar(8)), 112) AS d,
                       SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))
                           * ISNULL(CAST(UnitPrice AS DECIMAL(18,4)), 0)
                           * ISNULL(CAST(FXRate AS DECIMAL(18,6)), 1)) AS spend_irr
                FROM t_MRPRunResults
                WHERE RunID = :sim AND OrderType = 'Purchase'
                  AND ReleaseDateKey IS NOT NULL
                GROUP BY CONVERT(date, CAST(ReleaseDateKey AS varchar(8)), 112)
            )
            SELECT FORMAT(COALESCE(b.d, s.d), 'yyyy-MM') AS month,
                   ISNULL(b.spend_irr, 0) AS base_spend,
                   ISNULL(s.spend_irr, 0) AS sim_spend
            FROM base b
            FULL OUTER JOIN sim s ON b.d = s.d
            ORDER BY month
        """), {'base': base_id, 'sim': sim_id}).mappings().all()

        monthly_delta = []
        cumulative_base = 0.0
        cumulative_sim = 0.0
        for r in month_rows:
            base_spend = float(r['base_spend'] or 0)
            sim_spend = float(r['sim_spend'] or 0)
            cumulative_base += base_spend
            cumulative_sim += sim_spend

            month_key = str(r['month'] or '')
            try:
                first_day_key = int(month_key.replace('-', '') + '01') if month_key else None
            except (TypeError, ValueError):
                first_day_key = None
            label_en = (format_date(first_day_key, calendar='gregorian') or month_key)[:7] if first_day_key else month_key
            label_fa = (format_date(first_day_key, calendar='persian') or month_key)[:7] if first_day_key else month_key

            monthly_delta.append({
                'month': r['month'],
                'month_label_en': label_en,
                'month_label_fa': label_fa,
                'base_spend_irr': base_spend,
                'sim_spend_irr': sim_spend,
                'delta_spend_irr': sim_spend - base_spend,
                'cumulative_base_irr': cumulative_base,
                'cumulative_sim_irr': cumulative_sim,
            })

        # ---- Exception delta ----
        exc_base = conn.execute(text("""
            SELECT MessageType, COUNT(*) AS cnt
            FROM t_MRPExceptions WHERE PlanningNumber = :rid
            GROUP BY MessageType
        """), {'rid': base_id}).mappings().all()
        exc_sim = conn.execute(text("""
            SELECT MessageType, COUNT(*) AS cnt
            FROM t_MRPExceptions WHERE PlanningNumber = :rid
            GROUP BY MessageType
        """), {'rid': sim_id}).mappings().all()

        base_exc = {r['MessageType']: int(r['cnt']) for r in exc_base}
        sim_exc = {r['MessageType']: int(r['cnt']) for r in exc_sim}
        all_types = set(base_exc.keys()) | set(sim_exc.keys())
        exception_delta = [{
            'type': t,
            'base_count': base_exc.get(t, 0),
            'sim_count': sim_exc.get(t, 0),
            'delta_count': sim_exc.get(t, 0) - base_exc.get(t, 0),
        } for t in sorted(all_types)]

    # ---- Build response ----
    return jsonify({
        'success': True,
        'base_run': {**base_summary, 'run_id': base_id},
        'sim_run': {**sim_summary, 'run_id': sim_id},
        'delta': {
            'planned_orders': sim_summary['planned_orders'] - base_summary['planned_orders'],
            'total_qty': sim_summary['total_qty'] - base_summary['total_qty'],
            'total_spend_irr': sim_summary['total_spend_irr'] - base_summary['total_spend_irr'],
        },
        'item_deltas': item_deltas,
        'monthly_delta': monthly_delta,
        'exception_delta': exception_delta,
    })


@api_bp.route('/scenario-analysis/shortage-gantt', methods=['GET'])
@login_required
def scenario_shortage_gantt():
    """Shortage timeline for a baseline-vs-simulation comparison.

    Query: ?base_run_id=BASE&sim_run_id=SIM
    Returns monthly columns and per-product shortage windows (purchase orders
    with planned receipts in the simulation run).
    """
    import re
    from app.core.date_helpers import format_date

    base_id = request.args.get('base_run_id', '').strip()
    sim_id = request.args.get('sim_run_id', '').strip()
    tenant_id = _tenant_id()

    if not base_id or not sim_id:
        return jsonify({'error': 'base_run_id and sim_run_id are required'}), 400

    engine = get_engine()
    with engine.connect() as conn:
        # Validate both runs exist and belong to this tenant
        for rid in (base_id, sim_id):
            owned = conn.execute(text("""
                SELECT 1 FROM t_PlanningRuns
                WHERE PlanningNumber = :rid AND (TenantID = :tid OR :tid = 0)
            """), {'rid': rid, 'tid': tenant_id}).first()
            if not owned:
                return jsonify({'error': f'Run {rid} not found for this tenant'}), 404

        # Monthly range: all simulation result rows (not only purchase rows)
        range_row = conn.execute(text("""
            SELECT MIN(TRY_CAST(DateKey AS int)) AS min_key,
                   MAX(TRY_CAST(DateKey AS int)) AS max_key
            FROM t_MRPRunResults
            WHERE RunID = :sim AND TRY_CAST(DateKey AS int) IS NOT NULL
        """), {'sim': sim_id}).mappings().first()

        product_rows = conn.execute(text("""
            SELECT s.ProductID,
                   p.descEnglish AS ProductName,
                   p.descFarsi AS ProductNameLocal,
                   s.start_key,
                   s.end_key,
                   s.release_key,
                   s.total_qty,
                   CASE WHEN b.ProductID IS NULL THEN 1 ELSE 0 END AS is_new
            FROM (
                SELECT r.ProductID,
                       MIN(TRY_CAST(r.DateKey AS int)) AS start_key,
                       MAX(TRY_CAST(r.DateKey AS int)) AS end_key,
                       MIN(r.ReleaseDateKey) AS release_key,
                       SUM(CAST(r.PlannedOrderReceipts AS DECIMAL(18,4))) AS total_qty
                FROM t_MRPRunResults r
                WHERE r.RunID = :sim
                  AND r.OrderType = 'Purchase'
                  AND TRY_CAST(r.PlannedOrderReceipts AS DECIMAL(18,4)) > 0
                  AND TRY_CAST(r.DateKey AS int) IS NOT NULL
                GROUP BY r.ProductID
            ) s
            LEFT JOIN t_Product p ON p.ProductId = s.ProductID
            LEFT JOIN (
                SELECT DISTINCT r.ProductID
                FROM t_MRPRunResults r
                WHERE r.RunID = :base
                  AND r.OrderType = 'Purchase'
                  AND TRY_CAST(r.PlannedOrderReceipts AS DECIMAL(18,4)) > 0
            ) b ON b.ProductID = s.ProductID
            ORDER BY s.start_key, s.ProductID
        """), {'sim': sim_id, 'base': base_id}).mappings().all()

        # Shortage quantities from exceptions (more precise than planned qty)
        exc_rows = conn.execute(text("""
            SELECT ProductID, Details
            FROM t_MRPExceptions
            WHERE PlanningNumber = :sim AND MessageType = 'Shortage'
        """), {'sim': sim_id}).mappings().all()
        shortage_exc_qty = {}
        for e in exc_rows:
            m = re.search(r'Shortage of\s+([0-9]+(?:\.[0-9]+)?)\s+units', e['Details'] or '', re.IGNORECASE)
            if m:
                pid = e['ProductID']
                shortage_exc_qty[pid] = shortage_exc_qty.get(pid, 0.0) + float(m.group(1))

    # ---- Months array ----
    months = []
    min_key = int(range_row['min_key']) if range_row and range_row['min_key'] is not None else None
    max_key = int(range_row['max_key']) if range_row and range_row['max_key'] is not None else None
    if not min_key or not max_key:
        if product_rows:
            min_key = min(int(r['start_key']) for r in product_rows)
            max_key = max(int(r['end_key']) for r in product_rows)
    if min_key and max_key:
        y, m = min_key // 10000, (min_key // 100) % 100
        end_y, end_m = max_key // 10000, (max_key // 100) % 100
        while (y < end_y) or (y == end_y and m <= end_m):
            first_day_key = y * 10000 + m * 100 + 1
            label_en = f"{y:04d}-{m:02d}"
            label_fa = (format_date(first_day_key, calendar='persian') or '')[:7] or f"{y:04d}/{m:02d}"
            months.append({
                'month': label_en,
                'month_label_en': label_en,
                'month_label_fa': label_fa,
            })
            m += 1
            if m > 12:
                m = 1
                y += 1

    # ---- Product rows ----
    products = []
    for r in product_rows:
        start_key = int(r['start_key'])
        end_key = int(r['end_key'])
        release_key = int(r['release_key']) if r['release_key'] is not None else None
        total_qty = float(r['total_qty'] or 0)
        qty_missing = shortage_exc_qty.get(r['ProductID'], total_qty)
        product_name = r['ProductName'] or r['ProductID']
        product_name_local = r['ProductNameLocal'] or product_name

        try:
            s_date = datetime.strptime(str(start_key), '%Y%m%d')
            e_date = datetime.strptime(str(end_key), '%Y%m%d')
            weeks_short = max(1, int((e_date - s_date).days / 7))
        except Exception:
            weeks_short = 1

        products.append({
            'product_id': r['ProductID'],
            'product_name': product_name,
            'product_name_local': product_name_local,
            'shortage_start_key': start_key,
            'shortage_start_formatted_en': format_date(start_key, calendar='gregorian') if start_key else '',
            'shortage_start_formatted_fa': format_date(start_key, calendar='persian') if start_key else '',
            'shortage_end_key': end_key,
            'shortage_end_formatted_en': format_date(end_key, calendar='gregorian') if end_key else '',
            'shortage_end_formatted_fa': format_date(end_key, calendar='persian') if end_key else '',
            'release_date_key': release_key,
            'release_date_formatted_en': format_date(release_key, calendar='gregorian') if release_key else '',
            'release_date_formatted_fa': format_date(release_key, calendar='persian') if release_key else '',
            'quantity_missing': float(qty_missing),
            'quantity_available': 0.0,
            'is_new_shortage': bool(r['is_new']),
            'weeks_short': weeks_short,
        })

    return jsonify({
        'success': True,
        'months': months,
        'products': products,
    })


@api_bp.route('/scenario-analysis/item-detail', methods=['GET'])
@login_required
def scenario_item_detail():
    """Per-item drill-down for a base-vs-simulation scenario comparison.

    Query: ?base_run_id=BASE-001&sim_run_id=SIM-...&product_id=PROD-001
    Returns base/sim demand sources (aggregated from pegging across all dates)
    plus added/removed demand and current supply context for the item.
    """
    base_id = request.args.get('base_run_id', '').strip()
    sim_id = request.args.get('sim_run_id', '').strip()
    product_id = request.args.get('product_id', '').strip()
    tenant_id = _tenant_id()

    if not base_id or not sim_id or not product_id:
        return jsonify({'error': 'base_run_id, sim_run_id and product_id are required'}), 400

    engine = get_engine()
    with engine.connect() as conn:
        # Validate both runs exist and belong to this tenant
        for rid in (base_id, sim_id):
            owned = conn.execute(text("""
                SELECT 1 FROM t_PlanningRuns
                WHERE PlanningNumber = :rid AND (TenantID = :tid OR :tid = 0)
            """), {'rid': rid, 'tid': tenant_id}).first()
            if not owned:
                return jsonify({'error': f'Run {rid} not found for this tenant'}), 404

        # ---- Product info ----
        prod = conn.execute(text("""
            SELECT TOP 1 ProductId, descEnglish, descFarsi
            FROM t_Product WHERE ProductId = :pid
        """), {'pid': product_id}).mappings().first()
        product_name = (prod['descEnglish'] if prod and prod['descEnglish'] else product_id)
        product_name_local = (prod['descFarsi'] if prod else None)

        # ---- Demand sources per run (pegging aggregated across all dates) ----
        def load_demand_sources(run_id):
            pegs = conn.execute(text("""
                SELECT pg.SourceSOID, pg.SourceProjectID,
                       SUM(CAST(pg.Quantity AS DECIMAL(18,4))) AS Quantity,
                       MIN(pg.BOMLevel) AS BOMLevel
                FROM t_MRPPegging pg
                WHERE pg.RunID = :rid AND pg.ProductID = :pid
                GROUP BY pg.SourceSOID, pg.SourceProjectID
                ORDER BY pg.SourceSOID, pg.SourceProjectID
            """), {'rid': run_id, 'pid': product_id}).mappings().all()

            sources = []
            for p in pegs:
                so_info = {}
                if p['SourceSOID']:
                    so = conn.execute(text("""
                        SELECT TOP 1 SONumber, CustomerRef, PriorityRating, DeliveryDateKey
                        FROM stg_Rahkaran_SalesOrder WHERE SONumber = :so
                    """), {'so': p['SourceSOID']}).mappings().first()
                    if so:
                        so_info = dict(so)
                proj_info = {}
                if p['SourceProjectID']:
                    proj = conn.execute(text("""
                        SELECT TOP 1 OpportunityID, OpportunityName, Stage,
                               TRY_CAST(Probability AS INT) AS Probability,
                               ExpectedCloseDateKey
                        FROM t_Opportunity WHERE OpportunityID = :proj
                    """), {'proj': p['SourceProjectID']}).mappings().first()
                    if proj:
                        proj_info = dict(proj)
                sources.append({
                    'source_so_id': p['SourceSOID'],
                    'source_project_id': p['SourceProjectID'],
                    'quantity': float(p['Quantity'] or 0),
                    'bom_level': p['BOMLevel'],
                    'so': so_info or None,
                    'opportunity': proj_info or None,
                })
            return sources

        base_sources = load_demand_sources(base_id)
        sim_sources = load_demand_sources(sim_id)

        # Added = present in sim but not base; Removed = present in base but not sim
        def source_key(src):
            return (src.get('source_so_id') or '', src.get('source_project_id') or '')

        base_keys = {source_key(s) for s in base_sources}
        sim_keys = {source_key(s) for s in sim_sources}
        added_demand = [s for s in sim_sources if source_key(s) not in base_keys]
        removed_demand = [s for s in base_sources if source_key(s) not in sim_keys]

        # ---- Supply context (same logic as planned_order_why) ----
        supply = {'on_hand': [], 'open_pos': [], 'production_orders': []}

        try:
            onhand_rows = conn.execute(text("""
                SELECT inv.WarehouseRef AS WarehouseID, inv.AvailableQty,
                       w.Name AS WarehouseName
                FROM stg_Rahkaran_Inventory inv
                LEFT JOIN t_Warehouses w ON w.WarehouseID = inv.WarehouseRef
                WHERE inv.PartRef = :pid AND inv.TenantID = :tid AND inv.AvailableQty > 0
            """), {'pid': product_id, 'tid': tenant_id}).mappings().all()
        except Exception:
            onhand_rows = conn.execute(text("""
                SELECT ioh.WarehouseID, SUM(CAST(ioh.Qty AS DECIMAL(18,4))) AS AvailableQty,
                       w.Name AS WarehouseName
                FROM t_InventoryOnHand ioh
                LEFT JOIN t_Warehouses w ON w.WarehouseID = ioh.WarehouseID
                WHERE ioh.ProductID = :pid AND (ioh.TenantID = :tid OR :tid = 0)
                GROUP BY ioh.WarehouseID, w.Name
            """), {'pid': product_id, 'tid': tenant_id}).mappings().all()
        for r in onhand_rows:
            supply['on_hand'].append({
                'warehouse_id': r['WarehouseID'],
                'warehouse_name': r['WarehouseName'],
                'qty': float(r['AvailableQty'] or 0),
            })

        try:
            po_rows = conn.execute(text("""
                SELECT PONumber, SupplierRef, SupplierName, QtyOpen, UnitPrice,
                       CurrencyRef, ExpectedDateKey, OrderDateKey, Status
                FROM stg_Rahkaran_PurchaseOrder
                WHERE PartRef = :pid AND TenantID = :tid
                  AND QtyOpen > 0 AND Status IN ('Open','Approved')
                  AND ExpectedDateKey IS NOT NULL
            """), {'pid': product_id, 'tid': tenant_id}).mappings().all()
        except Exception:
            po_rows = []
        for r in po_rows:
            supply['open_pos'].append({
                'po_number': r['PONumber'],
                'supplier_id': r['SupplierRef'],
                'supplier_name': r['SupplierName'],
                'qty': float(r['QtyOpen'] or 0),
                'unit_price': float(r['UnitPrice']) if r['UnitPrice'] is not None else None,
                'currency': r['CurrencyRef'],
                'expected_date_key': r['ExpectedDateKey'],
                'order_date_key': r['OrderDateKey'],
                'status': r['Status'],
            })

        try:
            mo_rows = conn.execute(text("""
                SELECT ProductionOrderId, Status, OrderQuantity, StartDateKey, EndDateKey
                FROM t_ProductionOrder
                WHERE ProductId = :pid AND (TenantID = :tid OR :tid = 0)
                  AND Status IN ('Released','InProgress')
                  AND EndDateKey IS NOT NULL
            """), {'pid': product_id, 'tid': tenant_id}).mappings().all()
        except Exception:
            mo_rows = []
        for r in mo_rows:
            supply['production_orders'].append({
                'production_order_id': r['ProductionOrderId'],
                'status': r['Status'],
                'qty': float(r['OrderQuantity'] or 0),
                'start_date_key': r['StartDateKey'],
                'end_date_key': r['EndDateKey'],
            })

    return jsonify({
        'success': True,
        'base_run_id': base_id,
        'sim_run_id': sim_id,
        'product_id': product_id,
        'product_name': product_name,
        'product_name_local': product_name_local,
        'base_demand_sources': base_sources,
        'sim_demand_sources': sim_sources,
        'added_demand': added_demand,
        'removed_demand': removed_demand,
        'base_supply': supply,
        'sim_supply': supply,
    })


# ============================================================================
# SUBCONTRACTOR MANAGEMENT API ENDPOINTS
# ============================================================================

@api_bp.route('/subcontractors/stats', methods=['GET'])
@login_required
def subcontractors_stats():
    """KPI counts for subcontractors using existing tables."""
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.connect() as conn:
        total = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_Suppliers 
                WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                  AND Status = 'Active'
            """),
            {'tenant_id': tenant_id}
        ).scalar() or 0

        pending = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_ProductionOrderPurchaseOrder 
                WHERE Status IN ('Issued')
            """),
            {}
        ).scalar() or 0

        completed = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_ProductionOrderPurchaseOrder 
                WHERE Status = 'Received'
            """),
            {}
        ).scalar() or 0

        on_time = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_SupplierScorecard 
                WHERE CAST(OnTimeDeliveryPercent AS DECIMAL(18,4)) >= 90
            """),
            {}
        ).scalar() or 0

        total_scorecards = conn.execute(
            text("SELECT COUNT(*) FROM t_SupplierScorecard"),
            {}
        ).scalar() or 1

        on_time_percent = round((on_time / total_scorecards * 100), 1) if total_scorecards > 0 else 0

    return jsonify({
        'total': total,
        'pendingOrders': pending,
        'completedOrders': completed,
        'onTimePercent': on_time_percent
    })


@api_bp.route('/subcontractors/service-types', methods=['GET'])
@login_required
def get_service_types():
    """Get list of service types from t_ServiceType."""
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT ServiceTypeID, ServiceName, Category, Description,
                       StandardLeadTimeDays, IsActive
                FROM t_ServiceType
                WHERE IsActive = '1'
                ORDER BY ServiceName
            """),
            {}
        ).fetchall()

    service_types = []
    for r in rows:
        try:
            lead = int(r[4] or 0)
        except (ValueError, TypeError):
            lead = 0
        service_types.append({
            'id': r[0],
            'name': r[1],
            'category': r[2] or 'General',
            'description': r[3] or '',
            'leadTimeDays': lead,
            'isActive': str(r[5]) == '1' if r[5] is not None else False
        })

    return jsonify(service_types)


@api_bp.route('/subcontractors', methods=['GET'])
@login_required
def list_subcontractors():
    """List subcontractors with filters from t_Suppliers."""
    tenant_id = _tenant_id()
    lang = session.get('lang', 'en')

    service_type = request.args.get('service_type')
    rating = request.args.get('rating')
    active_only = request.args.get('active_only', 'true') == 'true'
    search = request.args.get('search', '')

    engine = get_engine()
    params = {'tenant_id': tenant_id}

    conditions = ["(TenantID = :tenant_id OR :tenant_id = 0)"]

    if active_only:
        conditions.append("Status = 'Active'")

    if search:
        conditions.append("(SupplierName LIKE :search OR SupplierCode LIKE :search OR ContactPerson LIKE :search)")
        params['search'] = f'%{search}%'

    if service_type:
        conditions.append("SupplierType = :service_type")
        params['service_type'] = service_type

    if rating:
        conditions.append("CAST(QualityRating AS DECIMAL(18,4)) >= :rating")
        params['rating'] = int(rating)

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT 
            SupplierID as id,
            SupplierCode as code,
            SupplierName as name,
            SupplierNameLocal as name_local,
            SupplierType as specialty,
            ContactPerson,
            Phone,
            Email,
            Website,
            LeadTimeDays,
            CAST(QualityRating AS DECIMAL(18,4)) as quality_rating,
            CAST(DeliveryRating AS DECIMAL(18,4)) as delivery_rating,
            CAST(OverallRating AS DECIMAL(18,4)) as overall_rating,
            Status,
            Address,
            City,
            Country,
            TenantID
        FROM t_Suppliers
        WHERE {where_clause}
        ORDER BY SupplierName
    """

    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()

    subcontractors = []
    for r in rows:
        name = r[2]
        if lang != 'en' and r[3] and str(r[3]).strip():
            name = r[3]

        subcontractors.append({
            'id': r[0],
            'code': r[1] or r[0],
            'name': name,
            'specialty': r[4] or 'Other',
            'contactPerson': r[5] or '',
            'phone': r[6] or '',
            'email': r[7] or '',
            'website': r[8] or '',
            'leadTimeDays': int(r[9] or 0) if str(r[9]).lstrip('-').isdigit() else 0,
            'qualityRating': float(r[10] or 0),
            'deliveryRating': float(r[11] or 0),
            'overallRating': float(r[12] or 0),
            'status': r[13] or 'Active',
            'address': r[14] or '',
            'city': r[15] or '',
            'country': r[16] or '',
            'isActive': r[13] == 'Active'
        })

    return jsonify(subcontractors)


@api_bp.route('/subcontractors/<string:subcontractor_id>', methods=['GET'])
@login_required
def get_subcontractor(subcontractor_id):
    """Get subcontractor detail from t_Suppliers."""
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT 
                    SupplierID as id,
                    SupplierCode as code,
                    SupplierName as name,
                    SupplierNameLocal as name_local,
                    SupplierType as specialty,
                    ContactPerson,
                    Phone,
                    Email,
                    Website,
                    PaymentTerms,
                    LeadTimeDays,
                    CAST(QualityRating AS DECIMAL(18,4)) as quality_rating,
                    CAST(DeliveryRating AS DECIMAL(18,4)) as delivery_rating,
                    CAST(PriceRating AS DECIMAL(18,4)) as price_rating,
                    CAST(OverallRating AS DECIMAL(18,4)) as overall_rating,
                    Status,
                    Address,
                    City,
                    Country,
                    TenantID
                FROM t_Suppliers
                WHERE SupplierID = :id
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'id': subcontractor_id, 'tenant_id': tenant_id}
        ).first()

        if not row:
            return jsonify({'error': 'Subcontractor not found'}), 404

    return jsonify({
        'id': row[0],
        'code': row[1] or row[0],
        'name': row[2],
        'nameLocal': row[3] or '',
        'specialty': row[4] or 'Other',
        'contactPerson': row[5] or '',
        'phone': row[6] or '',
        'email': row[7] or '',
        'website': row[8] or '',
        'paymentTerms': row[9] or '',
        'leadTimeDays': int(row[10] or 0) if str(row[10]).lstrip('-').isdigit() else 0,
        'qualityRating': float(row[11] or 0),
        'deliveryRating': float(row[12] or 0),
        'priceRating': float(row[13] or 0),
        'overallRating': float(row[14] or 0),
        'status': row[15] or 'Active',
        'address': row[16] or '',
        'city': row[17] or '',
        'country': row[18] or '',
        'isActive': row[15] == 'Active'
    })


@api_bp.route('/subcontractors/send', methods=['POST'])
@login_required
def send_to_subcontractor():
    """Send a job to a subcontractor."""
    data = request.get_json()
    order_id = data.get('orderId')
    supplier_id = data.get('supplierId')
    tenant_id = _tenant_id()

    if not order_id or not supplier_id:
        return jsonify({'error': 'Order ID and Supplier ID required'}), 400

    engine = get_engine()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    with engine.begin() as conn:
        order = conn.execute(
            text("""
                SELECT OrderType, Status, TenantID FROM t_ProductionOrder 
                WHERE ProductionOrderId = :oid
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()

        if not order:
            return jsonify({'error': 'Order not found'}), 404

        if order[0] != 'Subcontract':
            return jsonify({'error': 'Order is not a subcontract order'}), 400

        parent_tenant = order[2] if order[2] is not None else tenant_id
        po_id = str(uuid.uuid4()).upper()

        conn.execute(
            text("""
                INSERT INTO t_PurchaseOrder (
                    PurchaseOrderID, SupplierID, OrderDateKey, Status,
                    TenantID
                ) VALUES (
                    :po_id, :supplier_id, :date, 'Issued', :tenant_id
                )
            """),
            {
                'po_id': po_id,
                'supplier_id': supplier_id,
                'date': str(today_key),
                'tenant_id': parent_tenant
            }
        )

        conn.execute(
            text("""
                INSERT INTO t_ProductionOrderPurchaseOrder (
                    LinkID, ProductionOrderID, PurchaseOrderID, Status, CreatedDateKey
                ) VALUES (
                    :lid, :oid, :po_id, 'Issued', :date
                )
            """),
            {
                'lid': str(uuid.uuid4()).upper(),
                'oid': order_id,
                'po_id': po_id,
                'date': str(today_key)
            }
        )

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'Released'
                WHERE ProductionOrderId = :oid
            """),
            {'oid': order_id}
        )

    return jsonify({
        'message': 'Job sent to subcontractor',
        'purchaseOrderId': po_id,
        'sentDateKey': today_key,
        'sentDateFormatted': format_date_key(today_key)
    })


@api_bp.route('/subcontractors/receive', methods=['POST'])
@login_required
def receive_from_subcontractor():
    """Receive a completed job from subcontractor."""
    data = request.get_json()
    order_id = data.get('orderId')
    po_id = data.get('purchaseOrderId')
    received_qty = data.get('receivedQuantity', 0)
    quality_status = data.get('qualityStatus', 'Passed')
    tenant_id = _tenant_id()

    if not order_id or not po_id:
        return jsonify({'error': 'Order ID and Purchase Order ID required'}), 400

    engine = get_engine()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    with engine.begin() as conn:
        parent = conn.execute(
            text("SELECT 1 FROM t_ProductionOrder "
                 "WHERE ProductionOrderId = :oid "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'oid': order_id, 'tenant_id': tenant_id}
        ).first()
        if not parent:
            return jsonify({'error': 'Order not found'}), 404

        conn.execute(
            text("""
                UPDATE t_PurchaseOrder
                SET Status = 'Received',
                    DeliveryDateKey = :date
                WHERE PurchaseOrderID = :po_id
            """),
            {
                'po_id': po_id,
                'date': str(today_key)
            }
        )

        conn.execute(
            text("""
                UPDATE t_ProductionOrderPurchaseOrder
                SET Status = 'Received',
                    CreatedDateKey = :date
                WHERE ProductionOrderID = :oid AND PurchaseOrderID = :po_id
            """),
            {
                'oid': order_id,
                'po_id': po_id,
                'date': str(today_key)
            }
        )

        conn.execute(
            text("""
                UPDATE t_ProductionOrder
                SET Status = 'InProgress',
                    QualityStatus = :quality
                WHERE ProductionOrderId = :oid
            """),
            {
                'oid': order_id,
                'quality': quality_status
            }
        )

    return jsonify({
        'message': 'Job received from subcontractor',
        'qualityStatus': quality_status,
        'receivedDateKey': today_key,
        'receivedDateFormatted': format_date_key(today_key)
    })


@api_bp.route('/subcontractors/scorecard', methods=['POST'])
@login_required
def create_subcontractor_scorecard():
    """Create a scorecard entry for a subcontractor."""
    data = request.get_json()
    supplier_id = data.get('supplierId')
    tenant_id = _tenant_id()

    if not supplier_id:
        return jsonify({'error': 'Supplier ID required'}), 400

    engine = get_engine()
    today_key = int(datetime.now().strftime('%Y%m%d'))

    with engine.begin() as conn:
        supplier = conn.execute(
            text("SELECT 1 FROM t_Suppliers WHERE SupplierID = :id "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'id': supplier_id, 'tenant_id': tenant_id}
        ).first()

        if not supplier:
            return jsonify({'error': 'Supplier not found'}), 404

        scorecard_id = str(uuid.uuid4()).upper()

        conn.execute(
            text("""
                INSERT INTO t_SupplierScorecard (
                    ScorecardID, SupplierID, PeriodStartDateKey, PeriodEndDateKey,
                    QualityScore, DeliveryScore, PriceScore, ResponsivenessScore,
                    TechnicalSupportScore, OverallScore, OverallRating,
                    NumberOfOrders, NumberOfDefects, DefectRate,
                    AverageLeadTimeDays, OnTimeDeliveryPercent, TotalSpent,
                    ScorecardStatus, CreatedDateKey
                ) VALUES (
                    :id, :supplier_id, :period_start, :period_end,
                    :quality, :delivery, :price, :responsiveness,
                    :tech_support, :overall, :overall_rating,
                    :orders, :defects, :defect_rate,
                    :lead_time, :on_time, :spent,
                    'Draft', :created
                )
            """),
            {
                'id': scorecard_id,
                'supplier_id': supplier_id,
                'period_start': str(today_key),
                'period_end': str(today_key + 90),
                'quality': '0',
                'delivery': '0',
                'price': '0',
                'responsiveness': '0',
                'tech_support': '0',
                'overall': '0',
                'overall_rating': 'Pending',
                'orders': '0',
                'defects': '0',
                'defect_rate': '0',
                'lead_time': '0',
                'on_time': '0',
                'spent': '0',
                'created': str(today_key)
            }
        )

    return jsonify({
        'message': 'Scorecard created',
        'scorecardId': scorecard_id,
        'periodStartDateKey': today_key,
        'periodStartDateFormatted': format_date_key(today_key),
        'periodEndDateKey': today_key + 90,
        'periodEndDateFormatted': format_date_key(today_key + 90)
    })


# ============================================================================
# MAINTENANCE MANAGEMENT API ENDPOINTS
# ============================================================================

@api_bp.route('/maintenance/stats', methods=['GET'])
@login_required
def maintenance_stats():
    """KPI counts for maintenance."""
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.connect() as conn:
        scheduled = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_EquipmentMaintenance 
                WHERE Status = 'Scheduled'
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'tenant_id': tenant_id}
        ).scalar() or 0

        in_progress = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_EquipmentMaintenance 
                WHERE Status = 'InProgress'
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'tenant_id': tenant_id}
        ).scalar() or 0

        overdue = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_EquipmentMaintenance 
                WHERE Status IN ('Scheduled', 'InProgress')
                  AND TRY_CAST(NextMaintenanceDate AS DATE) < CAST(GETDATE() AS DATE)
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'tenant_id': tenant_id}
        ).scalar() or 0

        completed = conn.execute(
            text("""
                SELECT COUNT(*) FROM t_EquipmentMaintenance 
                WHERE Status = 'Completed'
                  AND (TenantID = :tenant_id OR :tenant_id = 0)
            """),
            {'tenant_id': tenant_id}
        ).scalar() or 0

    return jsonify({
        'scheduled': scheduled,
        'inProgress': in_progress,
        'overdue': overdue,
        'completed': completed
    })


@api_bp.route('/maintenance/equipment', methods=['GET'])
@login_required
def maintenance_equipment_list():
    """Get list of equipment for dropdown."""
    tenant_id = _tenant_id()

    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(
            text("""
                SELECT DISTINCT 
                    EquipmentID as id,
                    EquipmentName as name
                FROM t_EquipmentMaintenance
                WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                  AND EquipmentID IS NOT NULL
                ORDER BY EquipmentName
            """),
            {'tenant_id': tenant_id}
        ).fetchall()

    equipment = []
    for r in rows:
        equipment.append({
            'id': r[0],
            'name': r[1] or r[0],
            'code': r[0]
        })

    return jsonify(equipment)


@api_bp.route('/maintenance', methods=['GET'])
@login_required
def list_maintenance():
    """List maintenance records with filters."""
    tenant_id = _tenant_id()

    equipment_id = request.args.get('equipment_id')
    status = request.args.get('status')
    date_from = request.args.get('date_from')
    date_to = request.args.get('date_to')

    engine = get_engine()
    params = {'tenant_id': tenant_id}

    conditions = ["(TenantID = :tenant_id OR :tenant_id = 0)"]

    if equipment_id:
        conditions.append("EquipmentID = :equipment_id")
        params['equipment_id'] = equipment_id

    if status:
        conditions.append("Status = :status")
        params['status'] = status

    if date_from:
        conditions.append("TRY_CAST(NextMaintenanceDate AS DATE) >= TRY_CAST(:date_from AS DATE)")
        params['date_from'] = date_from

    if date_to:
        conditions.append("TRY_CAST(NextMaintenanceDate AS DATE) <= TRY_CAST(:date_to AS DATE)")
        params['date_to'] = date_to

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT 
            MaintenanceID as id,
            EquipmentID,
            EquipmentName,
            WorkCenterID,
            MaintenanceType as type,
            ScheduleType,
            IntervalDays,
            LastMaintenanceDate as lastMaintenance,
            NextMaintenanceDate as nextDue,
            Status,
            ActualDate as actualCompletionDate,
            TechnicianID,
            DurationHours,
            Cost,
            Notes,
            CreatedDate,
            ModifiedDate,
            TenantID
        FROM t_EquipmentMaintenance
        WHERE {where_clause}
        ORDER BY NextMaintenanceDate ASC, Status
    """

    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()

    maintenance = []
    for r in rows:
        status_display = r[9] or 'Scheduled'
        maintenance.append({
            'id': r[0],
            'equipmentId': r[1],
            'equipmentName': r[2] or r[1],
            'workCenterId': r[3],
            'type': r[4] or 'Preventive',
            'scheduleType': r[5] or 'Once',
            'intervalDays': int(r[6] or 0) if str(r[6]).lstrip('-').isdigit() else 0,
            'lastMaintenance': r[7] if r[7] else None,
            'nextDue': r[8] if r[8] else None,
            'status': status_display,
            'actualCompletionDate': r[10] if r[10] else None,
            'technicianId': r[11],
            'durationHours': float(r[12] or 0),
            'cost': float(r[13] or 0),
            'notes': r[14] or '',
            'createdDate': r[15],
            'modifiedDate': r[16]
        })

    return jsonify(maintenance)


@api_bp.route('/maintenance', methods=['POST'])
@login_required
def create_maintenance():
    """Create a new maintenance record."""
    data = request.get_json()
    tenant_id = _tenant_id()
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    equipment_id = data.get('equipmentId')
    maintenance_type = data.get('maintenanceType', 'Preventive')
    schedule_type = data.get('scheduleType', 'Once')
    interval_days = data.get('intervalDays', 0)
    last_date = data.get('lastDate')
    next_due = data.get('nextDue')
    work_center_id = data.get('workCenterId')
    description = data.get('description', '')

    if not equipment_id or not next_due:
        return jsonify({'error': 'Equipment and Next Due Date required'}), 400

    engine = get_engine()
    with engine.begin() as conn:
        equip_name = conn.execute(
            text("SELECT MachineName FROM t_Machine WHERE MachineID = :id"),
            {'id': equipment_id}
        ).scalar() or equipment_id

        try:
            max_val = conn.execute(
                text("SELECT MAX(TRY_CAST(MaintenanceID AS INT)) FROM t_EquipmentMaintenance")
            ).scalar()
            new_id = str((max_val or 0) + 1)
        except Exception:
            new_id = str(uuid.uuid4()).upper()

        conn.execute(
            text("""
                INSERT INTO t_EquipmentMaintenance (
                    MaintenanceID, EquipmentID, EquipmentName, WorkCenterID,
                    MaintenanceType, ScheduleType, IntervalDays,
                    LastMaintenanceDate, NextMaintenanceDate, Status,
                    Notes, CreatedDate, TenantID
                ) VALUES (
                    :id, :equip_id, :equip_name, :wc_id,
                    :type, :schedule_type, :interval,
                    :last_date, :next_due, 'Scheduled',
                    :desc, :created, :tenant_id
                )
            """),
            {
                'id': new_id,
                'equip_id': equipment_id,
                'equip_name': equip_name,
                'wc_id': work_center_id,
                'type': maintenance_type,
                'schedule_type': schedule_type,
                'interval': str(interval_days),
                'last_date': last_date if last_date else None,
                'next_due': next_due,
                'desc': description,
                'created': now,
                'tenant_id': tenant_id
            }
        )

    return jsonify({
        'message': 'Maintenance scheduled successfully',
        'id': new_id
    }), 201


@api_bp.route('/maintenance/<string:maintenance_id>/start', methods=['POST'])
@login_required
def start_maintenance(maintenance_id):
    """Start a maintenance work order."""
    tenant_id = _tenant_id()
    engine = get_engine()
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT Status FROM t_EquipmentMaintenance WHERE MaintenanceID = :id "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'id': maintenance_id, 'tenant_id': tenant_id}
        ).first()

        if not existing:
            return jsonify({'error': 'Maintenance record not found'}), 404

        if existing[0] == 'Completed':
            return jsonify({'error': 'Maintenance already completed'}), 400

        conn.execute(
            text("""
                UPDATE t_EquipmentMaintenance
                SET Status = 'InProgress',
                    ModifiedDate = :now
                WHERE MaintenanceID = :id
            """),
            {'id': maintenance_id, 'now': now}
        )

    return jsonify({'message': 'Maintenance started'})


@api_bp.route('/maintenance/<string:maintenance_id>/complete', methods=['POST'])
@login_required
def complete_maintenance(maintenance_id):
    """Complete a maintenance work order."""
    data = request.get_json()
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    tenant_id = _tenant_id()

    actual_date = data.get('actualDate')
    technician_id = data.get('technicianId')
    duration_hours = data.get('durationHours', 0)
    cost = data.get('cost', 0)
    notes = data.get('notes', '')

    if not actual_date:
        return jsonify({'error': 'Completion date required'}), 400

    engine = get_engine()
    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT Status, IntervalDays FROM t_EquipmentMaintenance WHERE MaintenanceID = :id "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'id': maintenance_id, 'tenant_id': tenant_id}
        ).first()

        if not existing:
            return jsonify({'error': 'Maintenance record not found'}), 404

        if existing[0] == 'Completed':
            return jsonify({'error': 'Maintenance already completed'}), 400

        try:
            interval = int(existing[1] or 0)
        except (TypeError, ValueError):
            interval = 0

        next_due = None
        if interval > 0:
            from datetime import datetime as _dt, timedelta
            actual_dt = _dt.strptime(actual_date, '%Y-%m-%d')
            next_dt = actual_dt + timedelta(days=interval)
            next_due = next_dt.strftime('%Y-%m-%d')

        conn.execute(
            text("""
                UPDATE t_EquipmentMaintenance
                SET Status = 'Completed',
                    ActualDate = :actual_date,
                    TechnicianID = :technician,
                    DurationHours = :duration,
                    Cost = :cost,
                    Notes = :notes,
                    LastMaintenanceDate = :last_date,
                    NextMaintenanceDate = COALESCE(:next_due, NextMaintenanceDate),
                    ModifiedDate = :now
                WHERE MaintenanceID = :id
            """),
            {
                'id': maintenance_id,
                'actual_date': actual_date,
                'technician': technician_id,
                'duration': str(duration_hours),
                'cost': str(cost),
                'notes': notes,
                'last_date': actual_date,
                'next_due': next_due,
                'now': now
            }
        )

    return jsonify({'message': 'Maintenance completed successfully'})


@api_bp.route('/maintenance/<string:maintenance_id>', methods=['PUT'])
@login_required
def update_maintenance(maintenance_id):
    """Update a maintenance record."""
    data = request.get_json()
    tenant_id = _tenant_id()
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    engine = get_engine()
    with engine.begin() as conn:
        existing = conn.execute(
            text("SELECT 1 FROM t_EquipmentMaintenance WHERE MaintenanceID = :id "
                 "AND (TenantID = :tenant_id OR :tenant_id = 0)"),
            {'id': maintenance_id, 'tenant_id': tenant_id}
        ).first()

        if not existing:
            return jsonify({'error': 'Maintenance record not found'}), 404

        updates = []
        params = {'id': maintenance_id, 'now': now}

        if 'maintenanceType' in data:
            updates.append("MaintenanceType = :type")
            params['type'] = data['maintenanceType']

        if 'scheduleType' in data:
            updates.append("ScheduleType = :schedule_type")
            params['schedule_type'] = data['scheduleType']

        if 'intervalDays' in data:
            updates.append("IntervalDays = :interval")
            params['interval'] = str(data['intervalDays'])

        if 'lastDate' in data:
            updates.append("LastMaintenanceDate = :last_date")
            params['last_date'] = data['lastDate']

        if 'nextDue' in data:
            updates.append("NextMaintenanceDate = :next_due")
            params['next_due'] = data['nextDue']

        if 'notes' in data:
            updates.append("Notes = :notes")
            params['notes'] = data['notes']

        if updates:
            updates.append("ModifiedDate = :now")
            sql = f"UPDATE t_EquipmentMaintenance SET {', '.join(updates)} WHERE MaintenanceID = :id"
            conn.execute(text(sql), params)

    return jsonify({'message': 'Maintenance updated successfully'})


@api_bp.route('/maintenance/export-csv', methods=['GET'])
@login_required
def export_maintenance_csv():
    """Export maintenance data to CSV."""
    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM t_EquipmentMaintenance")).fetchall()
        col_names = [desc[0] for desc in conn.execute(text("SELECT TOP 0 * FROM t_EquipmentMaintenance")).cursor.description]

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(col_names)
    for row in rows:
        writer.writerow(row)

    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={"Content-Disposition": "attachment;filename=maintenance_schedule.csv"}
    )

# ============================================================================
# PURCHASING OVERVIEW ENDPOINTS
# ============================================================================

def _po_default_run(conn, tenant_id):
    """Return the most recent completed run for the tenant, or None."""
    return conn.execute(text("""
        SELECT TOP 1 PlanningNumber
        FROM t_PlanningRuns
        WHERE (Mode = 'Live' OR Mode IS NULL)
        ORDER BY RunDate DESC
    """)).scalar()


def _po_filters(request):
    """Extract common filters from request.args."""
    return {
        'run_id':   request.args.get('run_id') or None,
        'project':  request.args.get('project') or None,
        'supplier': request.args.get('supplier') or None,
        'category': request.args.get('category') or None,
        'status':   request.args.get('status') or None,
        'search':   request.args.get('q') or None,
        'currency': request.args.get('currency') or 'IRR',  # display currency
    }


def _po_base_where(f, tenant_id):
    """Build the common WHERE clause fragment + params."""
    conds = ["(r.OrderType = 'Purchase')"]
    params = {'tid': tenant_id}
    if f['project']:
        conds.append("pg.SourceProjectID = :project")
        params['project'] = f['project']
    if f['search']:
        conds.append("r.ProductID LIKE :search")
        params['search'] = f"%{f['search']}%"
    if f['category']:
        conds.append("p.ProductCategoryCode = :category")
        params['category'] = f['category']
    return " AND ".join(conds), params


@api_bp.route('/purchasing-overview/stats', methods=['GET'])
@login_required
def purchasing_overview_stats():
    """KPI cards: total spend, items, open PO coverage, frozen shortages, next-30-day spend."""
    f = _po_filters(request)
    tenant_id = _tenant_id()
    engine = get_engine()

    with engine.connect() as conn:
        run_id = f['run_id'] or _po_default_run(conn, tenant_id)
        if not run_id:
            return jsonify({'error': 'No completed MRP run found'}), 404

        where, params = _po_base_where(f, tenant_id)
        params['rid'] = run_id

        # Total spend in native and IRR
        row = conn.execute(text(f"""
            SELECT
                COUNT(*)                                                AS items,
                SUM(CAST(r.PlannedOrderReceipts AS DECIMAL(18,4)))      AS total_qty,
                SUM(CAST(r.PlannedOrderReceipts AS DECIMAL(18,4))
                    * ISNULL(CAST(r.UnitPrice AS DECIMAL(18,4)), 0)
                    * ISNULL(CAST(r.FXRate AS DECIMAL(18,6)), 1))       AS spend_irr
            FROM t_MRPRunResults r
            LEFT JOIN t_MRPPegging pg ON pg.RunID = r.RunID
                                     AND pg.ProductID = r.ProductID
                                     AND pg.DateKey = r.DateKey
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.RunID = :rid AND {where}
        """), params).mappings().first()

        # Open PO coverage
        open_po = conn.execute(text("""
            SELECT SUM(CAST(QtyOpen AS DECIMAL(18,4)))
            FROM stg_Rahkaran_PurchaseOrder
            WHERE TenantID = :tid AND Status IN ('Open','Approved') AND QtyOpen > 0
        """), {'tid': tenant_id}).scalar() or 0

        # Frozen shortages
        frozen = conn.execute(text("""
            SELECT COUNT(*) FROM t_MRPExceptions
            WHERE PlanningNumber = :rid AND MessageType = 'FrozenStockConflict'
        """), {'rid': run_id}).scalar() or 0

        # Next-30-day spend
        from datetime import datetime, timedelta
        next_30 = int((datetime.now() + timedelta(days=30)).strftime('%Y%m%d'))
        n30 = conn.execute(text(f"""
            SELECT SUM(CAST(r.PlannedOrderReceipts AS DECIMAL(18,4))
                       * ISNULL(CAST(r.UnitPrice AS DECIMAL(18,4)), 0)
                       * ISNULL(CAST(r.FXRate AS DECIMAL(18,6)), 1))
            FROM t_MRPRunResults r
            LEFT JOIN t_MRPPegging pg ON pg.RunID = r.RunID
                                     AND pg.ProductID = r.ProductID
                                     AND pg.DateKey = r.DateKey
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.RunID = :rid AND r.ReleaseDateKey <= :next30 AND {where}
        """), {**params, 'next30': next_30}).scalar() or 0

        return jsonify({
            'run_id': run_id,
            'items': row['items'] or 0,
            'total_quantity': float(row['total_qty'] or 0),
            'total_spend_irr': float(row['spend_irr'] or 0),
            'open_po_qty': float(open_po),
            'frozen_shortages': frozen,
            'next_30_day_spend_irr': float(n30),
        })


@api_bp.route('/purchasing-overview/monthly', methods=['GET'])
@login_required
def purchasing_overview_monthly():
    """Receipts vs. releases by month, stacked bar data."""
    f = _po_filters(request)
    tenant_id = _tenant_id()
    engine = get_engine()

    with engine.connect() as conn:
        run_id = f['run_id'] or _po_default_run(conn, tenant_id)
        if not run_id:
            return jsonify({'error': 'No run'}), 404
        where, params = _po_base_where(f, tenant_id)
        params['rid'] = run_id

        rows = conn.execute(text(f"""
            SELECT
                FORMAT(CONVERT(date, CAST(r.ReleaseDateKey AS varchar(8)), 112), 'yyyy-MM') AS month_release,
                FORMAT(CONVERT(date, CAST(r.DateKey        AS varchar(8)), 112), 'yyyy-MM') AS month_receipt,
                SUM(CAST(r.PlannedOrderReceipts AS DECIMAL(18,4))
                    * ISNULL(CAST(r.UnitPrice AS DECIMAL(18,4)), 0)
                    * ISNULL(CAST(r.FXRate AS DECIMAL(18,6)), 1)) AS spend_irr
            FROM t_MRPRunResults r
            LEFT JOIN t_MRPPegging pg ON pg.RunID = r.RunID
                                     AND pg.ProductID = r.ProductID
                                     AND pg.DateKey = r.DateKey
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.RunID = :rid AND r.ReleaseDateKey IS NOT NULL AND {where}
            GROUP BY
                FORMAT(CONVERT(date, CAST(r.ReleaseDateKey AS varchar(8)), 112), 'yyyy-MM'),
                FORMAT(CONVERT(date, CAST(r.DateKey        AS varchar(8)), 112), 'yyyy-MM')
            ORDER BY 1
        """), params).mappings().all()

        return jsonify([{
            'month_release': r['month_release'],
            'month_receipt': r['month_receipt'],
            'spend_irr': float(r['spend_irr'] or 0),
        } for r in rows])


@api_bp.route('/purchasing-overview/top-items', methods=['GET'])
@login_required
def purchasing_overview_top_items():
    """Top 10 items ranked by planned spend."""
    f = _po_filters(request)
    tenant_id = _tenant_id()
    engine = get_engine()

    with engine.connect() as conn:
        run_id = f['run_id'] or _po_default_run(conn, tenant_id)
        if not run_id:
            return jsonify({'error': 'No run'}), 404
        where, params = _po_base_where(f, tenant_id)
        params['rid'] = run_id

        rows = conn.execute(text(f"""
            SELECT TOP 10
                r.ProductID,
                ISNULL(p.descEnglish, r.ProductID) AS ProductName,
                SUM(CAST(r.PlannedOrderReceipts AS DECIMAL(18,4))) AS total_qty,
                SUM(CAST(r.PlannedOrderReceipts AS DECIMAL(18,4))
                    * ISNULL(CAST(r.UnitPrice AS DECIMAL(18,4)), 0)
                    * ISNULL(CAST(r.FXRate AS DECIMAL(18,6)), 1)) AS spend_irr,
                MAX(r.Currency) AS Currency
            FROM t_MRPRunResults r
            LEFT JOIN t_MRPPegging pg ON pg.RunID = r.RunID
                                     AND pg.ProductID = r.ProductID
                                     AND pg.DateKey = r.DateKey
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.RunID = :rid AND {where}
            GROUP BY r.ProductID, p.descEnglish
            ORDER BY spend_irr DESC
        """), params).mappings().all()

        return jsonify([{
            'product_id': r['ProductID'],
            'product_name': r['ProductName'],
            'total_quantity': float(r['total_qty'] or 0),
            'spend_irr': float(r['spend_irr'] or 0),
            'currency': r['Currency'],
        } for r in rows])


@api_bp.route('/purchasing-overview/lines', methods=['GET'])
@login_required
def purchasing_overview_lines():
    """Paged detail rows for the main table."""
    f = _po_filters(request)
    tenant_id = _tenant_id()
    page = max(1, int(request.args.get('page', 1)))
    page_size = min(200, max(10, int(request.args.get('page_size', 50))))
    offset = (page - 1) * page_size

    engine = get_engine()
    with engine.connect() as conn:
        run_id = f['run_id'] or _po_default_run(conn, tenant_id)
        if not run_id:
            return jsonify({'error': 'No run'}), 404
        where, params = _po_base_where(f, tenant_id)
        params['rid'] = run_id
        params['limit'] = page_size
        params['offset'] = offset

        rows = conn.execute(text(f"""
            SELECT
                r.rowid,
                r.ProductID,
                ISNULL(p.descEnglish, r.ProductID) AS ProductName,
                ISNULL(p.descFarsi, r.ProductID) AS ProductNameLocal,
                p.ProductCategoryCode AS Category,
                r.DateKey,
                r.ReleaseDateKey,
                CAST(r.GrossRequirement AS DECIMAL(18,4)) AS GrossRequirement,
                CAST(r.PlannedOrderReceipts AS DECIMAL(18,4)) AS PlannedOrderReceipts,
                r.Currency,
                CAST(r.UnitPrice AS DECIMAL(18,4)) AS UnitPrice,
                CAST(r.FXRate AS DECIMAL(18,6)) AS FXRate,
                (CAST(r.PlannedOrderReceipts AS DECIMAL(18,4))
                 * ISNULL(CAST(r.UnitPrice AS DECIMAL(18,4)), 0)) AS spend_native,
                (CAST(r.PlannedOrderReceipts AS DECIMAL(18,4))
                 * ISNULL(CAST(r.UnitPrice AS DECIMAL(18,4)), 0)
                 * ISNULL(CAST(r.FXRate AS DECIMAL(18,6)), 1)) AS spend_irr,
                pg.SourceSOID,
                pg.SourceProjectID,
                p.ProcurementLeadTimeDays,
                p.MinOrderQty AS MOQ,
                p.BatchSize
            FROM t_MRPRunResults r
            LEFT JOIN t_MRPPegging pg ON pg.RunID = r.RunID
                                     AND pg.ProductID = r.ProductID
                                     AND pg.DateKey = r.DateKey
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.RunID = :rid AND {where}
            ORDER BY r.ReleaseDateKey, r.ProductID
            OFFSET :offset ROWS FETCH NEXT :limit ROWS ONLY
        """), params).mappings().all()

        total = conn.execute(text(f"""
            SELECT COUNT(*) FROM t_MRPRunResults r
            LEFT JOIN t_MRPPegging pg ON pg.RunID = r.RunID
                                     AND pg.ProductID = r.ProductID
                                     AND pg.DateKey = r.DateKey
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.RunID = :rid AND {where}
        """), {k: v for k, v in params.items() if k not in ('limit', 'offset')}).scalar()

        return jsonify({
            'run_id': run_id,
            'page': page,
            'page_size': page_size,
            'total': total,
            'results': [{
                'rowid': r['rowid'],
                'product_id': r['ProductID'],
                'product_name': r['ProductName'],
                'product_name_local': r['ProductNameLocal'],
                'category': r['Category'],
                'receipt_date_key': r['DateKey'],
                'release_date_key': r['ReleaseDateKey'],
                'gross_requirement': float(r['GrossRequirement'] or 0),
                'planned_order_receipts': float(r['PlannedOrderReceipts'] or 0),
                'currency': r['Currency'],
                'unit_price': float(r['UnitPrice']) if r['UnitPrice'] is not None else None,
                'fx_rate': float(r['FXRate']) if r['FXRate'] is not None else None,
                'spend_native': float(r['spend_native'] or 0),
                'spend_irr': float(r['spend_irr'] or 0),
                'source_so_id': r['SourceSOID'],
                'source_project_id': r['SourceProjectID'],
                'lead_time_days': r['ProcurementLeadTimeDays'],
                'moq': float(r['MOQ']) if r['MOQ'] is not None else None,
                'batch_size': float(r['BatchSize']) if r['BatchSize'] is not None else None,
            } for r in rows]
        })


@api_bp.route('/purchasing-overview/exceptions', methods=['GET'])
@login_required
def purchasing_overview_exceptions():
    """Exceptions panel for the run."""
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.connect() as conn:
        run_id = request.args.get('run_id') or _po_default_run(conn, tenant_id)
        if not run_id:
            return jsonify({'error': 'No run'}), 404

        rows = conn.execute(text("""
            SELECT e.MessageType, e.ProductID, e.Details, e.Priority, e.DateKey,
                   ISNULL(p.descEnglish, e.ProductID) AS ProductName
            FROM t_MRPExceptions e
            LEFT JOIN t_Product p ON p.ProductId = e.ProductID
            WHERE e.PlanningNumber = :rid AND e.Status = 'Open'
            ORDER BY e.Priority, e.MessageType, e.ProductID
        """), {'rid': run_id}).mappings().all()

        return jsonify({
            'run_id': run_id,
            'results': [{
                'type': r['MessageType'],
                'product_id': r['ProductID'],
                'product_name': r['ProductName'],
                'details': r['Details'],
                'priority': r['Priority'],
                'date_key': r['DateKey'],
            } for r in rows]
        })


@api_bp.route('/purchasing-overview/pegging/<int:result_id>', methods=['GET'])
@login_required
def purchasing_overview_pegging(result_id):
    """Pegging chain for one planned order (uses rowid, which is INT)."""
    tenant_id = _tenant_id()
    engine = get_engine()
    with engine.connect() as conn:
        # The one planned order
        order = conn.execute(text("""
            SELECT r.rowid, r.ProductID, r.DateKey, r.ReleaseDateKey,
                   r.PlannedOrderReceipts, r.OrderType,
                   p.descEnglish AS ProductName
            FROM t_MRPRunResults r
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.rowid = :rid
        """), {'rid': result_id}).mappings().first()
        if not order:
            return jsonify({'error': 'Planned order not found'}), 404

        # All pegging rows for this product/date
        pegs = conn.execute(text("""
            SELECT pg.SourceSOID, pg.SourceProjectID, pg.Quantity, pg.BOMLevel,
                   so.CustomerRef, so.PriorityRating, so.DeliveryDateKey,
                   inv.Number AS SONumber
            FROM t_MRPPegging pg
            LEFT JOIN stg_Rahkaran_SalesOrder so ON so.SONumber = pg.SourceSOID
            LEFT JOIN t_Project pr ON pr.ProjectID = pg.SourceProjectID
            WHERE pg.RunID = (SELECT RunID FROM t_MRPRunResults WHERE rowid = :rid)
              AND pg.ProductID = :pid AND pg.DateKey = :dk
        """), {'rid': result_id, 'pid': order['ProductID'],
               'dk': order['DateKey']}).mappings().all()

        return jsonify({
            'order': dict(order),
            'pegging': [dict(p) for p in pegs],
        })


@api_bp.route('/purchasing-overview/compare', methods=['GET'])
@login_required
def purchasing_overview_compare():
    """Compare two runs (e.g., current vs. baseline)."""
    tenant_id = _tenant_id()
    engine = get_engine()
    run_a = request.args.get('run_a')
    run_b = request.args.get('run_b')
    if not run_a or not run_b:
        return jsonify({'error': 'run_a and run_b required'}), 400

    with engine.connect() as conn:
        def summary(run_id):
            return conn.execute(text("""
                SELECT
                    COUNT(*) AS orders,
                    SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))
                        * ISNULL(CAST(UnitPrice AS DECIMAL(18,4)), 0)
                        * ISNULL(CAST(FXRate AS DECIMAL(18,6)), 1)) AS spend_irr
                FROM t_MRPRunResults
                WHERE RunID = :rid AND OrderType = 'Purchase'
            """), {'rid': run_id}).mappings().first() or {'orders': 0, 'spend_irr': 0}

        a = summary(run_a)
        b = summary(run_b)

        # Top changed items
        changed = conn.execute(text("""
            SELECT
                ISNULL(a.ProductID, b.ProductID) AS ProductID,
                ISNULL(CAST(a.PlannedOrderReceipts AS DECIMAL(18,4)), 0) AS qty_a,
                ISNULL(CAST(b.PlannedOrderReceipts AS DECIMAL(18,4)), 0) AS qty_b
            FROM
                (SELECT ProductID, SUM(PlannedOrderReceipts) AS PlannedOrderReceipts
                 FROM t_MRPRunResults WHERE RunID = :ra AND OrderType = 'Purchase'
                 GROUP BY ProductID) a
            FULL OUTER JOIN
                (SELECT ProductID, SUM(PlannedOrderReceipts) AS PlannedOrderReceipts
                 FROM t_MRPRunResults WHERE RunID = :rb AND OrderType = 'Purchase'
                 GROUP BY ProductID) b
                ON a.ProductID = b.ProductID
            ORDER BY ABS(ISNULL(CAST(b.PlannedOrderReceipts AS DECIMAL(18,4)), 0)
                       - ISNULL(CAST(a.PlannedOrderReceipts AS DECIMAL(18,4)), 0)) DESC
        """), {'ra': run_a, 'rb': run_b}).mappings().all()

        return jsonify({
            'run_a': {'id': run_a,
                      'orders': a['orders'] or 0,
                      'spend_irr': float(a['spend_irr'] or 0)},
            'run_b': {'id': run_b,
                      'orders': b['orders'] or 0,
                      'spend_irr': float(b['spend_irr'] or 0)},
            'changed_items': [dict(c) for c in changed[:20]],
        })


@api_bp.route('/purchasing-overview/export', methods=['GET'])
@login_required
def purchasing_overview_export():
    """CSV export of the filtered lines using shared csv helper."""
    from app.core.csv_io import write_csv_response
    f = _po_filters(request)
    tenant_id = _tenant_id()
    engine = get_engine()

    with engine.connect() as conn:
        run_id = f['run_id'] or _po_default_run(conn, tenant_id)
        if not run_id:
            return jsonify({'error': 'No run'}), 404
        where, params = _po_base_where(f, tenant_id)
        params['rid'] = run_id

        rows = conn.execute(text(f"""
            SELECT r.ProductID, ISNULL(p.descEnglish, r.ProductID) AS ProductName,
                   r.Currency, CAST(r.UnitPrice AS DECIMAL(18,4)) AS UnitPrice,
                   CAST(r.PlannedOrderReceipts AS DECIMAL(18,4)) AS Qty,
                   r.ReleaseDateKey, r.DateKey,
                   CAST(r.FXRate AS DECIMAL(18,6)) AS FXRate,
                   (CAST(r.PlannedOrderReceipts AS DECIMAL(18,4))
                    * ISNULL(CAST(r.UnitPrice AS DECIMAL(18,4)), 0)) AS SpendNative,
                   (CAST(r.PlannedOrderReceipts AS DECIMAL(18,4))
                    * ISNULL(CAST(r.UnitPrice AS DECIMAL(18,4)), 0)
                    * ISNULL(CAST(r.FXRate AS DECIMAL(18,6)), 1)) AS SpendIRR
            FROM t_MRPRunResults r
            LEFT JOIN t_MRPPegging pg ON pg.RunID = r.RunID
                                     AND pg.ProductID = r.ProductID
                                     AND pg.DateKey = r.DateKey
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.RunID = :rid AND {where}
            ORDER BY r.ReleaseDateKey, r.ProductID
        """), params).mappings().all()

        fieldnames = ['ProductID', 'ProductName', 'Currency', 'UnitPrice',
                      'Qty', 'ReleaseDateKey', 'DateKey', 'FXRate',
                      'SpendNative', 'SpendIRR']
        return write_csv_response(rows, fieldnames,
                                  f"purchasing_overview_{run_id}.csv")
                                  
                                  


@api_bp.route('/scenario/run', methods=['POST'])
@login_required
def run_scenario():
    """Run a what-if MRP scenario.
    Body:
      {
        "baseline_run_id": "BASE-001",           (required — for comparison)
        "description": "What if we accept Yazd 500kW",
        "forecast_scenario_id": "FC-PIPELINE-ALL",  (optional)
        "hypothetical_demand": [                 (optional — manual demand)
          {"product_id": "PRT-PV-550", "qty": 500, "delivery_date_key": 20270615, "priority": 1}
        ],
        "planningHorizonDays": 180
      }
    Returns:
      {"success": true, "run_id": "SIM-20261215...", "baseline_run_id": "BASE-001"}
    """
    data = request.get_json() or {}
    tenant_id = _tenant_id()
    if tenant_id == 0:
        return jsonify({'error': 'Super Admin cannot run scenarios. Switch to a tenant first.'}), 400

    baseline = data.get('baseline_run_id')
    if not baseline:
        return jsonify({'error': 'baseline_run_id is required'}), 400

    # Simulate a run ID — Simulation mode; never pollutes live plan
    now = datetime.now()
    run_id = f"SIM-{now.strftime('%Y%m%d%H%M%S')}"

    horizon = int(data.get('planningHorizonDays') or 180)
    description = data.get('description') or f"Scenario based on {baseline}"
    today_key = int(now.strftime('%Y%m%d'))

    engine = get_engine()

    # Insert planning run header
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO t_PlanningRuns
                (PlanningNumber, RunDate, IsSimulation, Priority,
                 Description, PlanningHorizonDays,
                 PlanningStartDateKey, PlanningEndDateKey,
                 Status, CreatedBy, TenantID, Mode, ForecastScenarioID,
                 BaselineRunID)
            VALUES
                (:pn, :date, '1', '2',
                 :desc, :horizon,
                 :start, :end,
                 'Running', :user, :tid, 'Simulation', :fcsid,
                 :baseline)
        """), {
            'pn': run_id,
            'date': now.strftime('%Y-%m-%d %H:%M:%S'),
            'desc': description,
            'horizon': str(horizon),
            'start': str(today_key),
            'end': str(int((now + timedelta(days=horizon)).strftime('%Y%m%d'))),
            'user': current_user.get_id(),
            'tid': tenant_id,
            'fcsid': data.get('forecast_scenario_id'),
            'baseline': baseline,
        })

    # Launch async
    import threading
    try:
        from app.services.mrp_service import run_mrp_async
        params = {
            'planningHorizonDays': horizon,
            'planningStartDateKey': today_key,
            'tenant_id': tenant_id,
            'isSimulation': True,
            'description': description,
            'forecast_scenario_id': data.get('forecast_scenario_id'),
            'hypothetical_demand': data.get('hypothetical_demand') or [],
        }
        thread = threading.Thread(target=run_mrp_async, args=(run_id, params, engine))
        thread.start()
    except Exception as e:
        with engine.begin() as conn:
            conn.execute(text("UPDATE t_PlanningRuns SET Status='Failed' WHERE PlanningNumber=:pn"),
                         {'pn': run_id})
        return jsonify({'error': str(e)}), 500

    return jsonify({
        'success': True,
        'run_id': run_id,
        'baseline_run_id': baseline,
    }), 202
    
    

# ============================================================================
# SQL YOU MUST RUN MANUALLY (do not run from application code)
# ----------------------------------------------------------------------------
# ALTER TABLE t_PlanningRuns
#     ADD PromotedFromPlanningNumber nvarchar(50) NULL;
#
# The promotion endpoint below writes this column after a promoted live run
# reaches Status='Completed'. Until the ALTER TABLE is applied, the update is
# skipped safely (the live run still completes normally).
# ============================================================================


@api_bp.route('/scenarios/<string:sim_planning_number>/promote', methods=['POST'])
@login_required
def promote_scenario_to_live(sim_planning_number):
    """Promote a simulation run to a new live MRP run.

    Copies the simulation's planning parameters (horizon, start date,
    forecast_scenario_id, tenant_id) and launches the existing async MRP path
    with isSimulation=False. Idempotent: if a non-failed live run with the same
    parameters already exists for the tenant, returns it instead of creating a
    duplicate. The simulation row is left untouched in history.
    """
    tenant_id = _tenant_id()
    if tenant_id == 0:
        return jsonify({'error': 'Super Admin cannot promote scenarios. Switch to a tenant first.'}), 400

    engine = get_engine()

    with engine.connect() as conn:
        sim = conn.execute(text("""
            SELECT PlanningNumber, RunDate, Status, Mode, IsSimulation,
                   TenantID, PlanningHorizonDays, HorizonDays,
                   PlanningStartDateKey, PlanningEndDateKey,
                   ForecastScenarioID, Description
            FROM t_PlanningRuns
            WHERE PlanningNumber = :pn
        """), {'pn': sim_planning_number}).mappings().first()

    if not sim:
        return jsonify({'error': 'Simulation run not found'}), 404

    sim_tenant = sim.get('TenantID')
    if sim_tenant not in (None, tenant_id, 0):
        return jsonify({'error': 'Run not found for this tenant'}), 404

    is_sim = (
        str(sim.get('IsSimulation') or '').strip().lower() in ('1', 'true')
        or str(sim.get('Mode') or '').strip().lower() == 'simulation'
    )
    if not is_sim:
        return jsonify({'error': 'Only simulation runs can be promoted to live.'}), 400

    def _as_int(value, default=None):
        if value is None or str(value).strip() == '':
            return default
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default

    horizon = _as_int(sim.get('PlanningHorizonDays'))
    if horizon is None:
        horizon = _as_int(sim.get('HorizonDays'), 90)
    if horizon is None or horizon <= 0:
        horizon = 90

    start_key = _as_int(sim.get('PlanningStartDateKey'))
    if start_key is None and sim.get('RunDate'):
        try:
            start_key = int(str(sim.get('RunDate'))[:10].replace('-', ''))
        except (TypeError, ValueError):
            start_key = None
    if start_key is None:
        start_key = int(datetime.now().strftime('%Y%m%d'))

    raw_scenario = sim.get('ForecastScenarioID')
    forecast_scenario_id = str(raw_scenario).strip() if raw_scenario not in (None, '') else None
    if forecast_scenario_id == '':
        forecast_scenario_id = None

    run_tenant_id = sim_tenant if sim_tenant not in (None, 0) else tenant_id
    description = sim.get('Description') or f"Promoted from {sim_planning_number}"

    # Idempotency: find an existing live run with the same planning parameters.
    with engine.connect() as conn:
        live_rows = conn.execute(text("""
            SELECT PlanningNumber, Status, PlanningHorizonDays, HorizonDays,
                   PlanningStartDateKey, ForecastScenarioID
            FROM t_PlanningRuns
            WHERE TenantID = :tid
              AND LOWER(ISNULL(CAST(Mode AS VARCHAR(30)), 'live')) <> 'simulation'
              AND LOWER(ISNULL(CAST(IsSimulation AS VARCHAR(10)), '0')) NOT IN ('1', 'true')
              AND LOWER(ISNULL(CAST(Status AS VARCHAR(30)), '')) <> 'failed'
            ORDER BY RunDate DESC, PlanningNumber DESC
        """), {'tid': run_tenant_id}).mappings().all()

    for row in live_rows:
        row_horizon = _as_int(row.get('PlanningHorizonDays'))
        if row_horizon is None:
            row_horizon = _as_int(row.get('HorizonDays'))
        row_start = _as_int(row.get('PlanningStartDateKey'))
        row_scenario = row.get('ForecastScenarioID')
        row_scenario = str(row_scenario).strip() if row_scenario not in (None, '') else None
        if (row_horizon == horizon and row_start == start_key
                and (row_scenario or '').lower() == (forecast_scenario_id or '').lower()):
            return jsonify({
                'new_planning_number': row['PlanningNumber'],
                'status': row.get('Status') or 'Running',
            }), 200

    # Generate a unique live planning number (MRP-YYYYMMDDHHMMSS).
    now = datetime.now()
    base_pn = f"MRP-{now.strftime('%Y%m%d%H%M%S')}"
    planning_number = base_pn
    with engine.connect() as conn:
        suffix = 1
        while conn.execute(
            text("SELECT 1 FROM t_PlanningRuns WHERE PlanningNumber = :pn"),
            {'pn': planning_number}
        ).first():
            planning_number = f"{base_pn}-P{suffix}"
            suffix += 1

    try:
        start_date = datetime.strptime(str(start_key), '%Y%m%d')
        end_key = int((start_date + timedelta(days=horizon)).strftime('%Y%m%d'))
    except ValueError:
        end_key = start_key

    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO t_PlanningRuns (
                PlanningNumber, RunDate, IsSimulation, Priority,
                Description, PlanningHorizonDays,
                PlanningStartDateKey, PlanningEndDateKey,
                Status, CreatedBy, TenantID, Mode, HorizonDays,
                ForecastScenarioID
            ) VALUES (
                :pn, :date, '0', '2',
                :desc, :horizon,
                :start, :end,
                'Running', :user, :tid, 'Live', :horizon,
                :fcsid
            )
        """), {
            'pn': planning_number,
            'date': now.strftime('%Y-%m-%d %H:%M:%S'),
            'desc': description,
            'horizon': str(horizon),
            'start': str(start_key),
            'end': str(end_key),
            'user': current_user.get_id(),
            'tid': run_tenant_id,
            'fcsid': forecast_scenario_id,
        })

    try:
        from app.services.mrp_service import run_mrp_async
        import threading

        params = {
            'planningHorizonDays': horizon,
            'planningStartDateKey': start_key,
            'tenant_id': run_tenant_id,
            'isSimulation': False,
            'description': description,
            'forecast_scenario_id': forecast_scenario_id,
        }

        def _run_promoted_live():
            try:
                run_mrp_async(planning_number, params, engine)
                # Record provenance only after the live run actually completes.
                # Column PromotedFromPlanningNumber is added via manual SQL.
                try:
                    with engine.begin() as conn:
                        conn.execute(text("""
                            UPDATE t_PlanningRuns
                            SET PromotedFromPlanningNumber = :sim_pn
                            WHERE PlanningNumber = :live_pn
                              AND Status = 'Completed'
                        """), {
                            'sim_pn': sim_planning_number,
                            'live_pn': planning_number,
                        })
                except Exception as upd_err:
                    print(f"⚠️ PromotedFromPlanningNumber update skipped: {upd_err}")
            except Exception as exc:
                print(f"⚠️ Promoted live run {planning_number} failed: {exc}")

        thread = threading.Thread(target=_run_promoted_live, daemon=True)
        thread.start()
    except Exception as e:
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE t_PlanningRuns SET Status = 'Failed' WHERE PlanningNumber = :pn"),
                {'pn': planning_number}
            )
        return jsonify({'error': str(e)}), 500

    return jsonify({
        'new_planning_number': planning_number,
        'status': 'Running',
    }), 200


@api_bp.route('/scenario-analysis/<string:run_id>', methods=['DELETE'])
@login_required
def delete_scenario_run(run_id):
    """Delete a simulation run (and its results, pegging, exceptions, logs).
    REFUSES to delete live/completed runs."""
    tenant_id = _tenant_id()
    if tenant_id == 0:
        return jsonify({'error': 'Super Admin cannot delete simulations. Switch to a tenant first.'}), 400

    engine = get_engine()
    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT IsSimulation, Mode, Status, TenantID, Description, RunDate
            FROM t_PlanningRuns
            WHERE PlanningNumber = :rid
        """), {'rid': run_id}).mappings().first()

        if not row:
            return jsonify({'error': 'Run not found'}), 404

        # Tenant ownership check
        if row['TenantID'] != tenant_id and row['TenantID'] != 0:
            return jsonify({'error': 'Run not found for this tenant'}), 404

        # Guard: only simulation runs are deletable
        is_sim = str(row['IsSimulation'] or '0') == '1' or (row['Mode'] or '').lower() == 'simulation'
        if not is_sim:
            return jsonify({
                'error': 'Only simulation runs can be deleted. Live/completed runs are part of the audit trail.'
            }), 400

        # Cascade: remove results, pegging, exceptions, logs
        conn.execute(text("DELETE FROM t_MRPRunResults WHERE RunID = :rid"), {'rid': run_id})
        conn.execute(text("DELETE FROM t_MRPPegging WHERE RunID = :rid"), {'rid': run_id})
        conn.execute(text("DELETE FROM t_MRPExceptions WHERE PlanningNumber = :rid"), {'rid': run_id})
        conn.execute(text("DELETE FROM t_RunLogs WHERE RunID = :rid"), {'rid': run_id})
        conn.execute(text("DELETE FROM t_PlanningRuns WHERE PlanningNumber = :rid"), {'rid': run_id})

    return jsonify({'success': True, 'deleted_run_id': run_id})
    

# ============================================================================
# BOM CASCADE — planned order tree
# ============================================================================

def _build_bom_node(conn, product_id, run_id, parent_qty, bom_level, visited, today_key):
    """Recursively build a BOM node with MRP quantities, dates, shortage flag."""
    if product_id in visited or bom_level > 12:
        return None
    visited = visited | {product_id}

    try:
        prod = conn.execute(text("""
            SELECT descEnglish, descFarsi, ProcurementType
            FROM t_Product WHERE ProductId = :pid
        """), {'pid': product_id}).mappings().first()

        mrp = conn.execute(text("""
            SELECT TOP 1 PlannedOrderReceipts, DateKey, ReleaseDateKey, ProjectedOnHand
            FROM t_MRPRunResults
            WHERE RunID = :rid AND ProductID = :pid
            ORDER BY DateKey
        """), {'rid': run_id, 'pid': product_id}).mappings().first()

        if mrp:
            qty = float(mrp['PlannedOrderReceipts'] or 0)
            receipt_key = int(mrp['DateKey']) if mrp['DateKey'] else None
            release_key = int(mrp['ReleaseDateKey']) if mrp['ReleaseDateKey'] else None
            poh = float(mrp['ProjectedOnHand'] or 0)
            estimated = False
        else:
            qty = float(parent_qty or 0)
            receipt_key = None
            release_key = None
            poh = 0.0
            estimated = True

        shortage = False
        if receipt_key:
            ex = conn.execute(text("""
                SELECT 1 FROM t_MRPExceptions
                WHERE PlanningNumber = :rid AND ProductID = :pid
                  AND MessageType = 'Shortage' AND DateKey = :dk
            """), {'rid': run_id, 'pid': product_id, 'dk': receipt_key}).first()
            shortage = ex is not None

        ptype = (prod['ProcurementType'] if prod else '') or ''
        order_type = 'Purchase' if ptype.strip().lower() in ('purchased', 'buy', 'buyed', 'external') else 'Manufacturing'

        children = []
        if order_type == 'Manufacturing':
            bom_rows = conn.execute(text("""
                SELECT ComponentProductID, Quantity, ScrapFactor,
                       COALESCE(TRY_CAST(BOMLevel AS INT), 0) AS BOMLevelInt
                FROM t_BOM
                WHERE ParentProductID = :pid
                  AND (IsActive = '1' OR IsActive = 1 OR IsActive IS NULL)
                  AND (COALESCE(EffectivityDateKey, EffectiveDateKey) IS NULL
                       OR TRY_CAST(COALESCE(EffectivityDateKey, EffectiveDateKey) AS INT) <= :today)
                  AND (ObsoleteDateKey IS NULL
                       OR TRY_CAST(ObsoleteDateKey AS INT) > :today)
                ORDER BY TRY_CAST(BOMLevel AS INT), ComponentProductID
            """), {'pid': product_id, 'today': today_key}).mappings().all()

            for b in bom_rows:
                child_qty = qty * float(b['Quantity'] or 1)
                child = _build_bom_node(conn, b['ComponentProductID'], run_id,
                                        child_qty, bom_level + 1, visited, today_key)
                if child:
                    children.append(child)

        from app.core.date_helpers import format_date
        rk_fa = format_date(release_key, calendar='persian') if release_key else ''
        rk_en = format_date(release_key, calendar='gregorian') if release_key else ''
        dk_fa = format_date(receipt_key, calendar='persian') if receipt_key else ''
        dk_en = format_date(receipt_key, calendar='gregorian') if receipt_key else ''

        return {
            'product_id': product_id,
            'product_name': prod['descEnglish'] if prod else product_id,
            'product_name_local': prod['descFarsi'] if prod else None,
            'bom_level': bom_level,
            'order_type': order_type,
            'planned_quantity': round(qty, 4),
            'release_date_key': release_key,
            'release_date_formatted_fa': rk_fa,
            'release_date_formatted_en': rk_en,
            'receipt_date_key': receipt_key,
            'receipt_date_formatted_fa': dk_fa,
            'receipt_date_formatted_en': dk_en,
            'projected_on_hand': round(poh, 4),
            'shortage_flag': shortage,
            'estimated': estimated,
            'children': children,
        }
    except Exception as e:
        print(f"⚠️ _build_bom_node error for {product_id}: {e}")
        return None



# ============================================================================
# EDITABLE PLANNING SUGGESTION — override planned order
# ============================================================================

@api_bp.route('/material-planning/planned-order/<int:rowid>/override', methods=['PUT'])
@login_required
def planned_order_override(rowid):
    """Override a planned order's quantity / dates / price before firming."""
    from decimal import Decimal

    data = request.get_json() or {}
    tenant_id = _tenant_id()
    engine = get_engine()

    with engine.begin() as conn:
        po = conn.execute(text("""
            SELECT RunID, ProductID, PlannedOrderReceipts, DateKey, ReleaseDateKey,
                   UnitPrice, IsFirmed
            FROM t_MRPRunResults WHERE rowid = :rid
        """), {'rid': rowid}).mappings().first()

        if not po:
            return jsonify({'error': 'Planned order not found'}), 404

        owned = conn.execute(text("""
            SELECT 1 FROM t_PlanningRuns
            WHERE PlanningNumber = :rid AND (TenantID = :tid OR :tid = 0)
        """), {'rid': po['RunID'], 'tid': tenant_id}).first()
        if not owned:
            return jsonify({'error': 'Run not found for this tenant'}), 404

        # A firmed order has already spawned a real MO/PO — overriding the
        # planned-order row no longer changes the real order, so disallow it.
        if po.get('IsFirmed') is not None and str(po['IsFirmed']) == '1':
            return jsonify({'error': 'This planned order is already firmed; overriding is not allowed.'}), 400

        sets = []
        params = {'rid': rowid}
        changed = False

        if 'planned_order_receipts' in data and data['planned_order_receipts'] is not None:
            qty = Decimal(str(data['planned_order_receipts']))
            sets.append("PlannedOrderReceipts = :qty")
            sets.append("PlannedOrderReleases = :qty")
            params['qty'] = qty
            changed = True

        if 'receipt_date_key' in data and data['receipt_date_key'] is not None:
            sets.append("DateKey = :dk")
            params['dk'] = int(data['receipt_date_key'])
            changed = True

        if 'release_date_key' in data and data['release_date_key'] is not None:
            sets.append("ReleaseDateKey = :relk")
            params['relk'] = int(data['release_date_key'])
            changed = True

        if 'unit_price' in data and data['unit_price'] is not None:
            sets.append("UnitPrice = :up")
            params['up'] = Decimal(str(data['unit_price']))
            changed = True

        # If the user didn't change any of the 4 editable fields, reject —
        # rather than silently marking the row overridden with no change.
        if not changed:
            return jsonify({'error': 'No fields to update'}), 400

        sets.append("IsOverridden = 1")
        sets.append("OverrideReason = :reason")
        sets.append("OverriddenBy = :by")
        sets.append("OverriddenAt = SYSDATETIME()")
        params['reason'] = data.get('override_reason', '')
        params['by'] = current_user.get_id()

        sql = "UPDATE t_MRPRunResults SET " + ", ".join(sets) + " WHERE rowid = :rid"
        conn.execute(text(sql), params)

        updated = conn.execute(text("""
            SELECT rowid, ProductID, DateKey, ReleaseDateKey,
                   PlannedOrderReceipts, PlannedOrderReleases, UnitPrice,
                   IsOverridden, OverrideReason, OverriddenBy, OverriddenAt
            FROM t_MRPRunResults WHERE rowid = :rid
        """), {'rid': rowid}).mappings().first()

        return jsonify({
            'success': True,
            'row': {
                'rowid': updated['rowid'],
                'product_id': updated['ProductID'],
                'date_key': updated['DateKey'],
                'release_date_key': updated['ReleaseDateKey'],
                'planned_order_receipts': float(updated['PlannedOrderReceipts'] or 0),
                'planned_order_releases': float(updated['PlannedOrderReleases'] or 0),
                'unit_price': float(updated['UnitPrice']) if updated['UnitPrice'] is not None else None,
                'is_overridden': bool(updated['IsOverridden']),
                'override_reason': updated['OverrideReason'],
                'overridden_by': updated['OverriddenBy'],
                'overridden_at': updated['OverriddenAt'].isoformat() if updated['OverriddenAt'] else None,
            }
        })
        
 


# ============================================================================
# AI SHORTAGE EXPLANATION — planned order drill-down
# ============================================================================

@api_bp.route('/material-planning/planned-order/<int:rowid>/ai-explain', methods=['POST'])
@login_required
def planned_order_ai_explain(rowid):
    """AI-powered explanation of a planned order's shortage + recommendations."""
    from app.core.ai_service import call_ai_for_mrp_explanation, AIServiceError
    from app.core.ai_prompts import build_mrp_shortage_prompt

    tenant_id = _tenant_id()
    engine = get_engine()

    with engine.connect() as conn:
        po = conn.execute(text("""
            SELECT r.RunID, r.ProductID, r.DateKey, r.ReleaseDateKey,
                   r.GrossRequirement, r.PlannedOrderReceipts, r.OrderType,
                   r.ProjectedOnHand,
                   p.descEnglish, p.descFarsi, p.ProcurementType,
                   p.ProcurementLeadTimeDays, p.SafetyStock
            FROM t_MRPRunResults r
            LEFT JOIN t_Product p ON p.ProductId = r.ProductID
            WHERE r.rowid = :rid
        """), {'rid': rowid}).mappings().first()

        if not po:
            return jsonify({'error': 'Planned order not found'}), 404

        owned = conn.execute(text("""
            SELECT 1 FROM t_PlanningRuns
            WHERE PlanningNumber = :rid AND (TenantID = :tid OR :tid = 0)
        """), {'rid': po['RunID'], 'tid': tenant_id}).first()
        if not owned:
            return jsonify({'error': 'Run not found for this tenant'}), 404

        exc_rows = conn.execute(text("""
            SELECT MessageType FROM t_MRPExceptions
            WHERE PlanningNumber = :rid AND ProductID = :pid
        """), {'rid': po['RunID'], 'pid': po['ProductID']}).mappings().all()
        exception_types = list({e['MessageType'] for e in exc_rows})

        peg_rows = conn.execute(text("""
            SELECT SourceSOID, SourceProjectID, Quantity
            FROM t_MRPPegging
            WHERE RunID = :rid AND ProductID = :pid AND DateKey = :dk
        """), {'rid': po['RunID'], 'pid': po['ProductID'], 'dk': po['DateKey']}).mappings().all()

        demand_sources = []
        for pg in peg_rows:
            ds_type = 'Sales Order' if pg['SourceSOID'] else 'Opportunity (Forecast)'
            detail = pg['SourceSOID'] or pg['SourceProjectID'] or '—'
            demand_sources.append({
                'type': ds_type,
                'detail': detail,
                'qty': float(pg['Quantity'] or 0),
            })

        # Supply: on-hand (staging or own table), open POs, production orders
        try:
            on_hand_val = conn.execute(text("""
                SELECT ISNULL(SUM(AvailableQty), 0) FROM stg_Rahkaran_Inventory
                WHERE PartRef = :pid AND TenantID = :tid
            """), {'pid': po['ProductID'], 'tid': tenant_id}).scalar() or 0
        except Exception:
            on_hand_val = conn.execute(text("""
                SELECT ISNULL(SUM(CAST(Qty AS DECIMAL(18,4))), 0) FROM t_InventoryOnHand
                WHERE ProductID = :pid AND (TenantID = :tid OR :tid = 0)
            """), {'pid': po['ProductID'], 'tid': tenant_id}).scalar() or 0

        try:
            po_qty_val = conn.execute(text("""
                SELECT ISNULL(SUM(QtyOpen), 0) FROM stg_Rahkaran_PurchaseOrder
                WHERE PartRef = :pid AND TenantID = :tid
                  AND Status IN ('Open','Approved')
            """), {'pid': po['ProductID'], 'tid': tenant_id}).scalar() or 0
        except Exception:
            po_qty_val = 0

        try:
            mo_qty_val = conn.execute(text("""
                SELECT ISNULL(SUM(OrderQuantity), 0) FROM t_ProductionOrder
                WHERE ProductId = :pid AND (TenantID = :tid OR :tid = 0)
                  AND Status IN ('Released','InProgress')
            """), {'pid': po['ProductID'], 'tid': tenant_id}).scalar() or 0
        except Exception:
            mo_qty_val = 0

        supply_summary = {
            'on_hand': float(on_hand_val),
            'open_po_qty': float(po_qty_val),
            'production_qty': float(mo_qty_val),
        }

        netting = {
            'gross_demand': float(po['GrossRequirement'] or 0),
            'net_requirement': float(po['PlannedOrderReceipts'] or 0),
            'safety_stock': float(po['SafetyStock'] or 0) if po['SafetyStock'] else 0,
            'release_date': str(po['ReleaseDateKey']) if po['ReleaseDateKey'] else '',
            'receipt_date': str(po['DateKey']) if po['DateKey'] else '',
        }

        lang = session.get('lang', 'en')
        product_name = (po['descFarsi'] if lang == 'fa' and po['descFarsi']
                        else po['descEnglish']) or po['ProductID']

    # Build prompts
    system_prompt, user_prompt = build_mrp_shortage_prompt(
        product_name=product_name,
        exception_types=exception_types,
        demand_sources=demand_sources,
        supply_summary=supply_summary,
        netting=netting,
        lang=lang,
    )

    # Call AI
    try:
        parsed = call_ai_for_mrp_explanation(system_prompt, user_prompt,
                                             temperature=0.3, max_tokens=800)
        return jsonify({
            'success': True,
            'explanation': parsed.get('explanation', ''),
            'actions': parsed.get('actions', []),
            'language': lang,
        })
    except AIServiceError as ae:
        return jsonify({
            'success': False,
            'error': str(ae),
        }), 500
    except Exception as e:
        print(f"⚠️ AI explain unexpected error: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': f'AI service error: {str(e)}',
        }), 500


# ============================================================================
# MRP — CHANGES SINCE LAST RUN
# ============================================================================

_MRP_CHANGE_TOLERANCE = 0.0001


def _mrp_changes_to_int(value):
    if value is None or value == '':
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _mrp_changes_to_float(value):
    if value is None or value == '':
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _mrp_changes_num(value):
    value = round(float(value or 0), 4)
    if abs(value) < 1e-9:
        return 0
    return int(value) if value == int(value) else value


def _mrp_changes_truthy(value):
    return str(value or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _mrp_changes_is_sim(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return int(value) != 0
    return _mrp_changes_truthy(value)


def _mrp_changes_run_dict(row):
    is_sim = _mrp_changes_is_sim(row.get('IsSimulation'))
    mode = row.get('Mode') or ('Simulation' if is_sim else 'Live')
    planning_number = row.get('PlanningNumber')
    return {
        'id': planning_number,
        'run_id': planning_number,
        'planning_number': planning_number,
        'run_date': row.get('RunDate'),
        'status': row.get('Status'),
        'mode': mode,
        'is_simulation': is_sim or str(mode).lower() == 'simulation',
        'description': row.get('Description') or '',
        'tenant_id': row.get('TenantID'),
    }


def _mrp_changes_aggregate(rows):
    """Group result rows by ProductID and summarize qty / dates per product."""
    products = {}
    for row in rows:
        product_id = row.get('ProductID')
        if not product_id:
            continue
        entry = products.setdefault(product_id, {
            'product_id': product_id,
            'product_name': row.get('ProductName') or product_id,
            'product_name_local': (row.get('ProductNameLocal')
                                   or row.get('ProductName') or product_id),
            'qty': 0.0,
            'planned_order_receipts': 0.0,
            'gross_requirement': 0.0,
            'date_keys': [],
            'release_date_keys': [],
            'order_types': [],
            'bom_levels': [],
            'schedule_keys': [],
        })

        receipt_qty = _mrp_changes_to_float(row.get('PlannedOrderReceipts'))
        gross_qty = _mrp_changes_to_float(row.get('GrossRequirement'))
        entry['qty'] += receipt_qty
        entry['planned_order_receipts'] += receipt_qty
        entry['gross_requirement'] += gross_qty

        date_key = _mrp_changes_to_int(row.get('DateKey'))
        release_key = _mrp_changes_to_int(row.get('ReleaseDateKey'))
        if date_key is not None:
            entry['date_keys'].append(date_key)
        if release_key is not None:
            entry['release_date_keys'].append(release_key)
        entry['schedule_keys'].append((date_key, release_key))

        order_type = row.get('OrderType')
        if order_type and order_type not in entry['order_types']:
            entry['order_types'].append(order_type)

        bom_level = row.get('BOMLevel')
        if bom_level is not None and bom_level != '':
            try:
                bom_level = int(float(bom_level))
                if bom_level not in entry['bom_levels']:
                    entry['bom_levels'].append(bom_level)
            except (TypeError, ValueError):
                pass

    for entry in products.values():
        entry['date_keys'].sort()
        entry['release_date_keys'].sort()
        entry['schedule_keys'].sort(key=lambda pair: (
            pair[0] is None, pair[0], pair[1] is None, pair[1]))
        entry['order_types'].sort()
        entry['bom_levels'].sort()
        entry['date_key'] = entry['date_keys'][0] if entry['date_keys'] else None
        entry['release_date_key'] = (
            entry['release_date_keys'][0] if entry['release_date_keys'] else None)
        entry['order_type'] = ', '.join(entry['order_types']) if entry['order_types'] else ''
        entry['bom_level'] = entry['bom_levels'][0] if entry['bom_levels'] else None

    return products


def _mrp_changes_summary(entry):
    return {
        'product_id': entry['product_id'],
        'product_name': entry['product_name'],
        'product_name_local': entry['product_name_local'],
        'qty': _mrp_changes_num(entry['qty']),
        'planned_order_receipts': _mrp_changes_num(entry['planned_order_receipts']),
        'gross_requirement': _mrp_changes_num(entry['gross_requirement']),
        'date_key': entry['date_key'],
        'release_date_key': entry['release_date_key'],
        'date_keys': entry['date_keys'],
        'release_date_keys': entry['release_date_keys'],
        'order_type': entry['order_type'],
        'bom_level': entry['bom_level'],
    }


def _mrp_changes_diff_reasons(previous, current):
    reasons = []
    if abs(current['qty'] - previous['qty']) > _MRP_CHANGE_TOLERANCE:
        reasons.append('qty')
    if (abs(current['planned_order_receipts'] - previous['planned_order_receipts'])
            > _MRP_CHANGE_TOLERANCE):
        reasons.append('planned_order_receipts')
    if (abs(current['gross_requirement'] - previous['gross_requirement'])
            > _MRP_CHANGE_TOLERANCE):
        reasons.append('gross_requirement')
    if current['date_keys'] != previous['date_keys']:
        reasons.append('date_key')
    if current['release_date_keys'] != previous['release_date_keys']:
        reasons.append('release_date_key')
    if (current['schedule_keys'] != previous['schedule_keys']):
        if (current['date_keys'] == previous['date_keys']
                and current['release_date_keys'] == previous['release_date_keys']):
            # Same individual dates, but the date/release pairing shifted.
            if 'date_key' not in reasons:
                reasons.append('date_key')
            if 'release_date_key' not in reasons:
                reasons.append('release_date_key')
    return reasons


def _mrp_changes_compare(previous, current):
    added, removed, changed, unchanged = [], [], [], []
    unique_ids = sorted(set(previous) | set(current))
    total_added = 0.0
    total_removed = 0.0
    total_changed = 0.0

    for product_id in unique_ids:
        prev = previous.get(product_id)
        curr = current.get(product_id)
        if prev is None and curr is not None:
            item = _mrp_changes_summary(curr)
            item['change_type'] = 'added'
            added.append(item)
            total_added += curr['qty']
        elif curr is None and prev is not None:
            item = _mrp_changes_summary(prev)
            item['change_type'] = 'removed'
            removed.append(item)
            total_removed += prev['qty']
        else:
            reasons = _mrp_changes_diff_reasons(prev, curr)
            if reasons:
                item = _mrp_changes_summary(curr)
                item.update({
                    'change_type': 'changed',
                    'changed_fields': reasons,
                    'previous_qty': _mrp_changes_num(prev['qty']),
                    'previous_planned_order_receipts': _mrp_changes_num(
                        prev['planned_order_receipts']),
                    'previous_gross_requirement': _mrp_changes_num(
                        prev['gross_requirement']),
                    'previous_date_key': prev['date_key'],
                    'previous_release_date_key': prev['release_date_key'],
                    'previous_date_keys': prev['date_keys'],
                    'previous_release_date_keys': prev['release_date_keys'],
                    'qty_delta': _mrp_changes_num(curr['qty'] - prev['qty']),
                    'planned_order_receipts_delta': _mrp_changes_num(
                        curr['planned_order_receipts'] - prev['planned_order_receipts']),
                    'gross_requirement_delta': _mrp_changes_num(
                        curr['gross_requirement'] - prev['gross_requirement']),
                })
                changed.append(item)
                total_changed += abs(curr['qty'] - prev['qty'])
            else:
                item = _mrp_changes_summary(curr)
                item['change_type'] = 'unchanged'
                unchanged.append(item)

    return {
        'added': added,
        'removed': removed,
        'changed': changed,
        'unchanged': unchanged,
        'counts': {
            'added': len(added),
            'removed': len(removed),
            'changed': len(changed),
            'unchanged': len(unchanged),
        },
        'totals': {
            'total_added_qty': _mrp_changes_num(total_added),
            'total_removed_qty': _mrp_changes_num(total_removed),
            'total_changed_qty': _mrp_changes_num(total_changed),
        },
    }


@api_bp.route('/mrp/changes', methods=['GET'])
@login_required
def mrp_changes_since_last_run():
    """Compare the latest completed live MRP run with the previous one."""
    tenant_id = _tenant_id()
    include_simulations = _mrp_changes_truthy(request.args.get('include_simulations'))
    engine = get_engine()

    conditions = ["(TenantID = :tid OR :tid = 0)"]
    if include_simulations:
        conditions.append("Status IN ('Completed', 'Simulation')")
    else:
        conditions.append("Status = 'Completed'")
        conditions.append(
            "LOWER(ISNULL(CAST(Mode AS VARCHAR(30)), 'live')) <> 'simulation'")
        conditions.append(
            "LOWER(ISNULL(CAST(IsSimulation AS VARCHAR(10)), '0')) NOT IN ('1', 'true')")
    where_clause = " AND ".join(conditions)

    with engine.connect() as conn:
        runs = conn.execute(
            text(f"""
                SELECT PlanningNumber, RunDate, Status, Mode, IsSimulation,
                       Description, TenantID
                FROM t_PlanningRuns
                WHERE {where_clause}
                ORDER BY RunDate DESC, PlanningNumber DESC
            """),
            {'tid': tenant_id},
        ).mappings().all()

        current_run_row = runs[0] if len(runs) >= 1 else None
        previous_run_row = runs[1] if len(runs) >= 2 else None

        if len(runs) < 2:
            current_run = _mrp_changes_run_dict(current_run_row) if current_run_row else None
            return jsonify({
                'no_previous_run': True,
                'message': 'At least two completed live MRP runs are required to compare changes.',
                'include_simulations': include_simulations,
                'current_run': current_run,
                'previous_run': None,
                'current_run_id': current_run['planning_number'] if current_run else None,
                'previous_run_id': None,
                'added': [],
                'removed': [],
                'changed': [],
                'unchanged': [],
                'counts': {'added': 0, 'removed': 0, 'changed': 0, 'unchanged': 0},
                'totals': {
                    'total_added_qty': 0,
                    'total_removed_qty': 0,
                    'total_changed_qty': 0,
                },
                'total_added_qty': 0,
                'total_removed_qty': 0,
                'total_changed_qty': 0,
            })

        current_run = _mrp_changes_run_dict(current_run_row)
        previous_run = _mrp_changes_run_dict(previous_run_row)
        current_run_id = current_run['planning_number']
        previous_run_id = previous_run['planning_number']

        result_rows = conn.execute(
            text("""
                SELECT
                    r.RunID,
                    r.ProductID,
                    r.DateKey,
                    r.ReleaseDateKey,
                    r.OrderType,
                    r.BOMLevel,
                    r.GrossRequirement,
                    r.PlannedOrderReceipts,
                    p.descEnglish AS ProductName,
                    p.descFarsi AS ProductNameLocal
                FROM t_MRPRunResults r
                LEFT JOIN t_Product p ON p.ProductId = r.ProductID
                WHERE r.RunID IN (:current_run, :previous_run)
                ORDER BY r.ProductID, r.rowid
            """),
            {'current_run': current_run_id, 'previous_run': previous_run_id},
        ).mappings().all()

    current_rows = [r for r in result_rows if r.get('RunID') == current_run_id]
    previous_rows = [r for r in result_rows if r.get('RunID') == previous_run_id]
    current_by_product = _mrp_changes_aggregate(current_rows)
    previous_by_product = _mrp_changes_aggregate(previous_rows)
    diff = _mrp_changes_compare(previous_by_product, current_by_product)

    totals = diff['totals']
    counts = diff['counts']
    counts['total'] = sum(counts.values())

    return jsonify({
        'no_previous_run': False,
        'include_simulations': include_simulations,
        'current_run': current_run,
        'previous_run': previous_run,
        'current_run_id': current_run_id,
        'previous_run_id': previous_run_id,
        'added': diff['added'],
        'removed': diff['removed'],
        'changed': diff['changed'],
        'unchanged': diff['unchanged'],
        'counts': counts,
        'totals': totals,
        'total_added_qty': totals['total_added_qty'],
        'total_removed_qty': totals['total_removed_qty'],
        'total_changed_qty': totals['total_changed_qty'],
    })
