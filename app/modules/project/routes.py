# app/modules/project/routes.py
from flask import render_template, session, current_app, jsonify, redirect
from flask_login import login_required
from sqlalchemy.sql import text
from . import project_bp


# ============================================================================
# PROJECT MODULE - PAGE ROUTES
# ============================================================================

@project_bp.route('/project_portfolio')
@login_required
def portfolio_page():
    """Project portfolio overview page."""
    return render_template('project_portfolio.html')


@project_bp.route('/dashboard/<string:project_id>')
@login_required
def dashboard(project_id):
    """Project dashboard page."""
    engine = current_app.extensions['sqlalchemy'].engine
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT ProjectName, Status, PercentComplete, ProjectManager FROM t_Project WHERE ProjectID = :pid"),
            {'pid': project_id}
        ).fetchone()
        if not result:
            return "Project not found", 404
        m = result._mapping
        project = {
            'id': project_id,
            'name': m['ProjectName'],
            'status': m['Status'],
            'percent_complete': m['PercentComplete'] or 0,
            'manager': m['ProjectManager'] or 'Not assigned'
        }
    return render_template('project_dashboard.html', project_id=project_id, project=project)


@project_bp.route('/milestones/<string:project_id>')
@login_required
def milestones_page(project_id):
    """Project milestones page."""
    return render_template('project_milestones.html', project_id=project_id)


@project_bp.route('/resources/<string:project_id>')
@login_required
def resources_page(project_id):
    """Project resources page."""
    return render_template('project_resources.html', project_id=project_id)


@project_bp.route('/bom/<string:project_id>')
@login_required
def project_bom_page(project_id):
    """Project BOM page."""
    return render_template('project_bom.html', project_id=project_id)


@project_bp.route('/deliverables/<string:project_id>')
@login_required
def deliverables_page(project_id):
    """Project deliverables page."""
    return render_template('project_deliverables.html', project_id=project_id)


@project_bp.route('/customer_projects')
@login_required
def customer_projects_list():
    """Customer projects list page."""
    return render_template('customer_projects_list.html')


@project_bp.route('/customer_projects/<string:cp_id>')
@login_required
def customer_project_detail(cp_id):
    """Customer project detail page."""
    return render_template('customer_project_detail.html', cp_id=cp_id)


@project_bp.route('/product-tree')
@login_required
def product_tree():
    """Product tree page - shows product hierarchy for current project."""
    project_id = session.get('current_project_id', 'All')
    return render_template('product_tree.html', project_id=project_id)


@project_bp.route('/certificates/<string:project_id>')
@login_required
def project_certificates(project_id):
    """Project certificates list page."""
    return render_template('project_certificates_list.html', project_id=project_id)


@project_bp.route('/certificate/<string:cert_id>')
@login_required
def certificate_detail(cert_id):
    """Certificate detail page."""
    return render_template('project_certificate_detail.html', cert_id=cert_id)


@project_bp.route('/boq/<string:project_id>')
@login_required
def project_boq(project_id):
    """Project Bill of Quantities page."""
    return render_template('project_boq.html', project_id=project_id)


@project_bp.route('/ms-project-integration')
@login_required
def ms_project_integration_index():
    """
    Index route for MS Project Integration.

    If a project is selected in the session (via the sidebar project
    selector), redirect to its detail page. Otherwise render the
    integration page in its empty-state so the user can choose a project.
    """
    project_id = session.get('current_project_id', 'All')

    if not project_id or str(project_id).lower() == 'all':
        # This path is served by this index route, so redirecting back to it
        # would loop. Delegate to the per-project renderer for the empty-state.
        return ms_project_integration('')

    return redirect(f'/project/ms-project-integration/{project_id}')


@project_bp.route('/ms-project-integration/<string:project_id>')
@login_required
def ms_project_integration(project_id):
    """MS Project integration page."""
    tenant_id = session.get('tenant_id', 1)
    engine = current_app.extensions['sqlalchemy'].engine

    projects = []
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT ProjectID, ProjectName, ProjectCode
                FROM t_Project
                WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                UNION
                SELECT CompanyProjectID, ProjectName, ProjectNumber
                FROM t_CompanyProject
                WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                ORDER BY ProjectID
            """), {'tenant_id': tenant_id}).fetchall()
            projects = [
                {
                    'ProjectID': row[0],
                    'ProjectName': row[1],
                    'ProjectCode': row[2],
                }
                for row in rows
            ]
    except Exception as e:
        current_app.logger.warning(
            "Could not load projects for MS Project Integration: %s", e
        )

    valid_ids = {
        str(p['ProjectID']).strip()
        for p in projects
        if p.get('ProjectID')
    }
    selected_id = str(project_id or '').strip()
    if (not selected_id or selected_id.lower() == 'all'
            or selected_id not in valid_ids):
        selected_id = ''

    return render_template(
        'project_ms_integration.html',
        project_id=selected_id,
        projects=projects,
    )