# app/modules/admin/__init__.py
from flask import (Blueprint, render_template, flash, redirect, url_for,
                   request, current_app, abort)
from flask_login import login_required, current_user
from functools import wraps
from sqlalchemy.sql import text
import json
import os
import uuid

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for('auth.login'))
        from app import db
        with db.engine.connect() as conn:
            row = conn.execute(
                text("SELECT UserRoles FROM t_Users WHERE UserID = :uid"),
                {'uid': current_user.get_id()}
            ).fetchone()
            roles = json.loads(row[0]) if row and row[0] else []
            if 'ADMIN' not in roles:
                flash('Admin access required', 'danger')
                return redirect(url_for('dashboard.dashboard'))
        return f(*args, **kwargs)
    return decorated


# ============================================================================
# ADMIN PAGE ROUTES
# ============================================================================
# Note: Workflow Designer has been moved to the Workflow module at
# /workflow/designer. The old route redirects for backward compatibility.
# ============================================================================

@admin_bp.route('/users')
@login_required
@admin_required
def users():
    """Users & Roles management page."""
    return render_template('admin/users.html')


@admin_bp.route('/internal-users')
@login_required
@admin_required
def internal_users():
    return render_template('admin/internal_users.html')


@admin_bp.route('/external-users')
@login_required
@admin_required
def external_users():
    return render_template('admin/external_users.html')


@admin_bp.route('/role-permissions')
@login_required
@admin_required
def role_permissions():
    return render_template('admin/role_permissions.html')


@admin_bp.route('/workflow-designer')
@login_required
@admin_required
def workflow_designer():
    """Redirect to the new Workflow Designer location in the Workflow module."""
    flash('Workflow Designer has been moved to the Workflow module.', 'info')
    return redirect(url_for('workflow.workflow_designer'))


@admin_bp.route('/system-config')
@login_required
@admin_required
def system_config():
    return render_template('admin/system_config.html')


@admin_bp.route('/audit-log')
@login_required
@admin_required
def audit_log():
    return render_template('admin/audit_log.html')


@admin_bp.route('/portal-settings')
@login_required
@admin_required
def portal_settings():
    return render_template('admin/portal_settings.html')


@admin_bp.route('/project-roles')
@login_required
@admin_required
def project_roles():
    return render_template('admin/project_roles.html')


@admin_bp.route('/document-types/<string:doc_id>')
@login_required
@admin_required
def document_type_detail(doc_id):
    return render_template('admin/document_type_detail.html', doc_id=doc_id)


@admin_bp.route('/document-types')
@login_required
@admin_required
def document_types():
    return render_template('admin/document_types.html')


# ============================================================================
# TENANT BRANDING (Super Admin only)
# ----------------------------------------------------------------------------
# Edits CompanyName / CompanyNameLocal / PrimaryColor / LogoURL / WebsiteURL
# on t_Tenants.
# Logos are stored on disk under static/uploads/tenants/<TenantID>/ (that
# folder is git-ignored) and only the URL is stored in the database.
#
# Access is checked against the user's HOME tenant (current_user.tenant_id),
# NOT session['tenant_id']: a Super Admin who has switched into tenant 9 must
# still be able to open this page, and a tenant user must never reach it.
# ============================================================================

MAX_LOGO_BYTES = 1024 * 1024  # 1 MB
LOGO_URL_PREFIX = '/static/uploads/tenants'


def super_admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for('auth.login'))
        if str(getattr(current_user, 'tenant_id', '')) != '0':
            abort(403)
        return f(*args, **kwargs)
    return decorated


def _detect_image_ext(data):
    """
    Identify PNG / JPEG / WebP from the file's first bytes.

    The browser-supplied filename and MIME type are never trusted, and SVG is
    deliberately not accepted (it can carry scripts).
    """
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp'
    return None


def _logo_dir(tenant_id):
    return os.path.join(current_app.static_folder, 'uploads', 'tenants', str(int(tenant_id)))


def _delete_logo_file(tenant_id, logo_url):
    """Remove a previously uploaded logo, only if it lives in this tenant's folder."""
    prefix = f"{LOGO_URL_PREFIX}/{int(tenant_id)}/"
    if not logo_url or not logo_url.startswith(prefix):
        return
    path = os.path.join(_logo_dir(tenant_id), os.path.basename(logo_url[len(prefix):]))
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError as e:
        print(f"Could not delete old logo {path}: {e}")


def _load_tenant_row(conn, tenant_id):
    row = conn.execute(
        text("""SELECT TenantID, CompanyName, CompanyNameLocal, LogoURL,
                       PrimaryColor, IsActive, WebsiteURL
                FROM t_Tenants WHERE TenantID = :tid"""),
        {'tid': tenant_id}
    ).fetchone()
    if not row:
        return None
    t = dict(row._mapping)
    from app.core.context_processors import is_valid_hex_color
    # Only validated colours reach the template (it writes them into style="")
    t['PrimaryColorSafe'] = t['PrimaryColor'] if is_valid_hex_color(t['PrimaryColor']) else None
    return t


@admin_bp.route('/tenant-branding')
@login_required
@super_admin_required
def tenant_branding():
    """List all tenants with their current brand."""
    from app import db
    from app.core.context_processors import is_valid_hex_color
    with db.engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT TenantID, CompanyName, CompanyNameLocal, LogoURL,
                   PrimaryColor, IsActive, WebsiteURL
            FROM t_Tenants ORDER BY TenantID
        """)).fetchall()
    tenants = []
    for r in rows:
        t = dict(r._mapping)
        t['PrimaryColorSafe'] = t['PrimaryColor'] if is_valid_hex_color(t['PrimaryColor']) else None
        tenants.append(t)
    return render_template('admin/tenant_branding.html', tenants=tenants)


@admin_bp.route('/tenant-branding/<int:tenant_id>', methods=['GET', 'POST'])
@login_required
@super_admin_required
def tenant_branding_edit(tenant_id):
    """Edit one tenant's name, colour and logo."""
    from app import db
    from app.core.context_processors import is_valid_hex_color, normalize_website_url

    with db.engine.connect() as conn:
        tenant = _load_tenant_row(conn, tenant_id)
    if not tenant:
        abort(404)

    if request.method == 'GET':
        return render_template('admin/tenant_branding_edit.html', tenant=tenant)

    # ---- POST: validate -------------------------------------------------
    company_name = (request.form.get('company_name') or '').strip()
    company_name_local = (request.form.get('company_name_local') or '').strip()
    primary_color = (request.form.get('primary_color') or '').strip()
    website_input = (request.form.get('website_url') or '').strip()
    website_url = normalize_website_url(website_input)
    remove_logo = request.form.get('remove_logo') == '1'
    upload = request.files.get('logo')

    errors = []
    if not company_name:
        errors.append('Company name is required.')
    if len(company_name) > 200 or len(company_name_local) > 200:
        errors.append('Names can be at most 200 characters.')
    if not is_valid_hex_color(primary_color):
        errors.append('Choose a valid colour.')
    if website_input and not website_url:
        errors.append('Enter a valid website address, for example https://sheedsun.com')

    logo_bytes, logo_ext = None, None
    if upload and upload.filename:
        logo_bytes = upload.stream.read(MAX_LOGO_BYTES + 1)
        if len(logo_bytes) > MAX_LOGO_BYTES:
            errors.append('The logo is larger than 1 MB. Use a smaller image.')
        else:
            logo_ext = _detect_image_ext(logo_bytes)
            if not logo_ext:
                errors.append('The logo must be a PNG, JPG or WebP image.')

    if errors:
        for msg in errors:
            flash(msg, 'danger')
        # Keep what the admin typed; keep the stored logo for the preview.
        tenant.update({
            'CompanyName': company_name,
            'CompanyNameLocal': company_name_local,
            'WebsiteURL': website_input,
            'PrimaryColorSafe': primary_color if is_valid_hex_color(primary_color) else tenant['PrimaryColorSafe'],
        })
        return render_template('admin/tenant_branding_edit.html', tenant=tenant), 400

    # ---- POST: save ------------------------------------------------------
    old_logo_url = tenant['LogoURL']
    new_logo_url = old_logo_url
    new_file_path = None

    if logo_bytes is not None:
        # A fresh file name per upload means browsers never show a stale
        # cached logo after a replacement.
        os.makedirs(_logo_dir(tenant_id), exist_ok=True)
        fname = f"logo_{uuid.uuid4().hex[:12]}.{logo_ext}"
        new_file_path = os.path.join(_logo_dir(tenant_id), fname)
        with open(new_file_path, 'wb') as fh:
            fh.write(logo_bytes)
        new_logo_url = f"{LOGO_URL_PREFIX}/{int(tenant_id)}/{fname}"
    elif remove_logo:
        new_logo_url = None

    try:
        with db.engine.begin() as conn:
            conn.execute(
                text("""UPDATE t_Tenants
                        SET CompanyName = :name,
                            CompanyNameLocal = :name_local,
                            PrimaryColor = :color,
                            LogoURL = :logo,
                            WebsiteURL = :website
                        WHERE TenantID = :tid"""),
                {'name': company_name,
                 'name_local': company_name_local or None,
                 'color': primary_color.lower(),
                 'logo': new_logo_url,
                 'website': website_url,
                 'tid': tenant_id}
            )
    except Exception as e:
        print(f"Tenant branding update failed for tenant {tenant_id}: {e}")
        if new_file_path and os.path.isfile(new_file_path):
            os.remove(new_file_path)
        flash('Could not save the branding. Please try again.', 'danger')
        return redirect(url_for('admin.tenant_branding_edit', tenant_id=tenant_id))

    if new_logo_url != old_logo_url:
        _delete_logo_file(tenant_id, old_logo_url)

    # Show the new brand immediately instead of after the cache expires
    from app.core.context_processors import clear_tenant_cache
    clear_tenant_cache(tenant_id)

    flash('Branding saved.', 'success')
    return redirect(url_for('admin.tenant_branding'))
