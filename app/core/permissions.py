"""
Permission checking utilities - SQL Server compatible (tenant-scoped).
"""

from functools import wraps
from flask import abort, g, session, current_app
from flask_login import current_user
from sqlalchemy.sql import text
import json
import logging

logger = logging.getLogger(__name__)


# ============================================================================
# TENANT MODULE CACHE (per-request, avoids 50+ SELECTs per page load)
# ============================================================================

def _get_tenant_modules():
    """
    Return the set of enabled module codes for the current tenant.
    Cached in Flask's `g` object for the duration of the request.
    Tenant 0 (Super Admin) gets a sentinel `{'*'}` meaning "all modules".
    """
    if hasattr(g, '_tenant_modules_cache'):
        return g._tenant_modules_cache

    tenant_id = session.get('tenant_id', 1)

    # Super Admin — everything is always enabled
    if tenant_id == 0:
        g._tenant_modules_cache = {'*'}
        return g._tenant_modules_cache

    # Reuse the shared tenant-module TTL cache (pooled engine connection)
    try:
        from app.core.context_processors import _load_tenant_modules
        modules = set(_load_tenant_modules(tenant_id))
    except Exception as e:
        logger.warning("Error loading tenant modules: %s", e)
        modules = set()
    g._tenant_modules_cache = modules
    return modules


# ============================================================================
# CORE PERMISSION CHECK
# ============================================================================

def has_permission(permission_code):
    """Check if current user has a specific permission (tenant-scoped)."""
    if not current_user or not current_user.is_authenticated:
        return False

    # Load the user's roles once from the User object (already fetched by
    # Flask-Login's user_loader for this request).
    roles = []
    if hasattr(current_user, 'UserRoles') and current_user.UserRoles:
        try:
            parsed_roles = (json.loads(current_user.UserRoles)
                            if isinstance(current_user.UserRoles, str)
                            else current_user.UserRoles)
            if isinstance(parsed_roles, list):
                roles = parsed_roles
        except (json.JSONDecodeError, TypeError):
            roles = []

    # 1) Admin has all permissions
    if 'ADMIN' in roles:
        return True

    # 2) User-level permissions JSON in t_Users.Permissions
    if hasattr(current_user, 'Permissions') and current_user.Permissions:
        try:
            if isinstance(current_user.Permissions, str):
                perms = json.loads(current_user.Permissions)
            else:
                perms = current_user.Permissions
            if isinstance(perms, dict) and perms.get(permission_code, False):
                return True
        except (json.JSONDecodeError, TypeError):
            pass

    # 3) Role-level permissions via database (tenant-scoped)
    user_id = current_user.get_id()
    if not user_id or not roles:
        return False

    tenant_id = session.get('tenant_id', 1)

    # Per-request cache so repeated decorator checks don't re-query the DB.
    cache_key = ('perm', str(user_id), permission_code, tenant_id)
    if hasattr(g, '_permission_cache') and cache_key in g._permission_cache:
        return g._permission_cache[cache_key]

    def _cache_result(value):
        if not hasattr(g, '_permission_cache'):
            g._permission_cache = {}
        g._permission_cache[cache_key] = value
        return value

    try:
        engine = current_app.extensions['sqlalchemy'].engine
        with engine.connect() as conn:
            # Named params: roles... + permission_code + tenant_id (x2)
            # The `OR :tenant = 0` clause makes Super Admin (tenant 0) bypass
            # the t_RolePermissions TenantID filter entirely.
            role_params = {f'r{i}': role for i, role in enumerate(roles)}
            placeholders = ', '.join(f':r{i}' for i in range(len(roles)))
            query = f"""
                SELECT TOP 1 1
                FROM t_RolePermissions rp
                JOIN t_Permissions p ON rp.PermissionID = p.PermissionID
                JOIN t_Roles r ON rp.RoleID = r.RoleID
                WHERE r.RoleCode IN ({placeholders})
                  AND p.PermissionCode = :perm
                  AND (rp.TenantID = :tenant OR :tenant = 0)
            """
            params = dict(role_params, perm=permission_code, tenant=tenant_id)
            found = conn.execute(text(query), params).fetchone() is not None
            return _cache_result(found)
    except Exception as e:
        logger.warning("Error checking permission: %s", e)
        return False


# ============================================================================
# DECORATORS
# ============================================================================

def require_module(module_code):
    """
    Ensure the current tenant has the given module enabled.
    Tenant 0 (Super Admin) always passes.
    """
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            modules = _get_tenant_modules()
            # Super Admin wildcard
            if '*' in modules:
                return f(*args, **kwargs)
            # Normalize the requested module code
            normalized = (module_code or '').strip().lower()
            if normalized == 'supplychain':
                normalized = 'supply_chain'
            if normalized not in modules:
                abort(403)
            return f(*args, **kwargs)
        return decorated_function
    return decorator


def require_permission(permission_code):
    """Require a specific permission (implies module check should be done separately)."""
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not has_permission(permission_code):
                abort(403)
            return f(*args, **kwargs)
        return decorated_function
    return decorator