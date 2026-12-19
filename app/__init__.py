# app/__init__.py
from flask import Flask, session, request, redirect, url_for, jsonify, current_app
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from config import Config


import json
import logging
import sqlite3  # For workflow_tasks context processor
import threading
import time

logger = logging.getLogger(__name__)

db = SQLAlchemy()
login_manager = LoginManager()

# ----------------------------------------------------------------------
# Project selector cache (t_Project + t_CompanyProject)
# ----------------------------------------------------------------------
_PROJECTS_CACHE_TTL = 60
_projects_cache = {}  # tenant_id -> (expires_at_monotonic, list[dict])
_projects_cache_lock = threading.Lock()


def clear_projects_cache(tenant_id=None):
    """Drop cached project lists (one tenant, or all when tenant_id is None)."""
    with _projects_cache_lock:
        if tenant_id is None:
            _projects_cache.clear()
        else:
            _projects_cache.pop(tenant_id, None)


def create_app(config_class=Config):
    app = Flask(__name__,
                template_folder='../templates',
                static_folder='../static')

    # ------------------------------------------------------------------
    # REQUEST / RESPONSE LOGGING (debug only — no console spam per asset)
    # ------------------------------------------------------------------
    @app.before_request
    def log_every_request():
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("REQUEST: %s %s", request.method, request.path)
            logger.debug("SESSION: user_id=%s, demo_industry=%s, tenant_id=%s",
                         session.get('user_id'), session.get('demo_industry'),
                         session.get('tenant_id'))

    @app.after_request
    def log_every_response(response):
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("RESPONSE: %s %s -> %s", request.method, request.path,
                         response.status_code)
            if response.status_code in (301, 302, 303, 307, 308):
                logger.debug("REDIRECT TO: %s", response.headers.get('Location'))
        return response

    app.config.from_object(config_class)

    # ================================================================
    # REGISTER CONTEXT PROCESSORS FIRST (BEFORE BLUEPRINTS)
    # ================================================================
    from app.core.demo_industry import industry_bp

    from app.core.context_processors import inject_industry_context, inject_current_time
    app.context_processor(inject_industry_context)
    app.context_processor(inject_current_time)
    print("✅ Industry/tenant context processors registered")

    # Register Jinja2 filter for date formatting
    from app.core.utils import format_date_filter
    app.jinja_env.filters['format_date'] = format_date_filter

    # ------------------------------------------------------------------
    # PRODUCT IDENTITY HELPERS
    # ------------------------------------------------------------------
    # Product catalogs contain thousands of items, so the numeric/text ID is
    # just as important as the description. These helpers render a consistent
    # "name with muted ID underneath" block (tables/detail views) and an
    # "ID — Name" label (select options / compact text).
    from markupsafe import Markup, escape

    def _product_parts(product_id, product_name):
        pid = '' if product_id is None else str(product_id).strip()
        name = '' if product_name is None else str(product_name).strip()
        return pid, name

    def product_label(product_id, product_name=None, separator=' — '):
        pid, name = _product_parts(product_id, product_name)
        if pid and name:
            return f'{pid}{separator}{name}'
        return name or pid

    def product_identity(product_name, product_id, link=None, link_target=None):
        pid, name = _product_parts(product_id, product_name)
        if not name:
            return Markup(escape(pid))
        if not pid:
            if link:
                target = f' target="{escape(link_target)}"' if link_target else ''
                return Markup(f'<a href="{escape(link)}"{target}>{escape(name)}</a>')
            return Markup(escape(name))
        if link:
            target = f' target="{escape(link_target)}"' if link_target else ''
            name_html = f'<a href="{escape(link)}"{target}>{escape(name)}</a>'
        else:
            name_html = f'<span class="product-identity-name">{escape(name)}</span>'
        return Markup(
            f'<span class="product-identity">{name_html}'
            f'<small class="product-identity-id">{escape(pid)}</small></span>'
        )

    app.jinja_env.globals['product_label'] = product_label
    app.jinja_env.globals['product_identity'] = product_identity
    app.jinja_env.filters['product_label'] = product_label

    # Set database URI
    if not app.config.get('SQLALCHEMY_DATABASE_URI'):
        db_path = app.config.get('DB_PATH')
        if db_path:
            app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{db_path}'
        else:
            import os
            basedir = os.path.abspath(os.path.dirname(__file__))
            app.config['SQLALCHEMY_DATABASE_URI'] = (
                f'sqlite:///{os.path.join(basedir, "..", "Instances", "MRP_database.db")}'
            )

    if 'SQLALCHEMY_TRACK_MODIFICATIONS' not in app.config:
        app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

    print(f"✅ Config loaded successfully")

    # Initialize extensions
    db.init_app(app)
    login_manager.init_app(app)

    # Register teardown for raw pyodbc connections stored on Flask's `g`.
    from app.core.database import init_db
    init_db(app)

    from app.cli.translation_sync import sync_translations
    app.cli.add_command(sync_translations)

    # ------------------------------------------------------------------
    # USER CLASS AND LOADER
    # ------------------------------------------------------------------
    from flask_login import UserMixin

    class User(UserMixin):
        def __init__(self, user_id, username, fullname, email,
                     portal_access=False, company_id=None,
                     default_calendar='gregorian', language_code='en',
                     tenant_id=0, user_roles='[]'):
            self.id = str(user_id)
            self.username = username
            self.fullname = fullname
            self.email = email
            self.portal_access = portal_access
            self.company_id = company_id
            self.default_calendar = default_calendar or 'gregorian'
            self.language_code = language_code or 'en'
            self.tenant_id = tenant_id if tenant_id is not None else 0
            # Capital U, capital R — matches `hasattr(current_user, 'UserRoles')`
            # in app/core/permissions.py has_permission().
            self.UserRoles = user_roles if user_roles is not None else '[]'

        def get_id(self):
            return self.id

    from app.core.date_helpers import display_date, format_date, date_to_key

    @app.context_processor
    def inject_date_helpers():
        return {
            'display_date': display_date,
            'format_date': format_date,
            'date_to_key': date_to_key,
            'current_calendar': lambda: session.get('calendar', 'gregorian'),
            'current_language': lambda: session.get('lang', 'en'),
        }

    @login_manager.user_loader
    def load_user(user_id):
        from sqlalchemy.sql import text
        try:
            with db.engine.connect() as conn:
                row = conn.execute(
                    text("""SELECT UserID, Username, FullName, Email, PortalAccess,
                                  CompanyID, DefaultCalendar, LanguageCode,
                                  TenantID, UserRoles
                           FROM t_Users WHERE UserID = :uid"""),
                    {'uid': user_id}
                ).fetchone()
                if row:
                    return User(row[0], row[1], row[2], row[3],
                                bool(row[4]), row[5], row[6], row[7], row[8], row[9])
        except Exception as e:
            logger.warning("User loader error: %s", e)
        return None

    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Please log in to access this page.'
    login_manager.login_message_category = 'info'

    @login_manager.unauthorized_handler
    def unauthorized():
        """
        JSON 401 for API routes (so fetch() doesn't receive the login-page HTML),
        redirect to login for all HTML page routes.

        IMPORTANT: pass request.full_path (path + ?query), NOT request.url
        (which is absolute and gets rejected by the open-redirect guard).
        """
        from flask import request, redirect, url_for, jsonify
        if request.path.startswith('/api/'):
            return jsonify({'error': 'Not authenticated', 'status': 401}), 401
        # request.full_path includes '?' even when there is no query string,
        # so strip the trailing '?' to keep the URL clean.
        next_target = request.full_path.rstrip('?') or request.path
        return redirect(url_for('auth.login', next=next_target))

    # ================================================================
    # REGISTER INDUSTRY BLUEPRINT (MUST BE BEFORE OTHER BLUEPRINTS)
    # ================================================================
    app.register_blueprint(industry_bp)
    print("✅ Industry blueprint registered")

    # ------------------------------------------------------------------
    # IMPORT ALL BLUEPRINTS (72 Pages - V43 FINAL)
    # ------------------------------------------------------------------

    # --- AUTH ---
    from app.modules.auth import auth_bp
    from app.modules.auth.api import auth_api_bp  # <--- ADDED: auth API blueprint

    # --- DASHBOARD (3 pages) ---
    from app.modules.dashboard import dashboard_bp, dashboard_api_bp

    # --- PROJECTS (6 pages) ---
    from app.modules.project import project_bp
    from app.modules.project.api import api_bp as project_api_bp

    # --- ENGINEERING (8 pages) ---
    from app.modules.engineering import engineering_bp
    from app.modules.engineering.api import api_bp as engineering_api_bp

    # --- MANUFACTURING (8 pages) ---
    from app.modules.manufacturing import manufacturing_bp, api_bp as manufacturing_api_bp

    # --- QUALITY (10 pages) ---
    from app.modules.quality import quality_bp
    try:
        from app.modules.quality.api import quality_api
    except ImportError:
        quality_api = None
        print("⚠️ quality_api not found - will register later if available")

    # --- SUPPLY CHAIN (7 pages) ---
    from app.modules.supply_chain import supply_chain_bp, api_bp as supply_chain_api_bp

    # --- CRM & SALES (4 pages) ---
    from app.modules.crm import crm_bp, crm_api_bp

    # --- CRM AI (paste-text → extract entities) ---
    from app.modules.crm.ai_routes import ai_bp

    # --- SYNC (Hamkaran → MRP generic sync registry) ---
    from app.core.sync_api import sync_bp

    # --- GLOBAL DATE DISPLAY API (session-aware, DimDate-backed) ---
    from app.core.date_api import date_utils_bp

    # --- FINANCE (4 pages) ---
    try:
        from app.modules.finance import finance_bp, finance_api_bp
    except ImportError:
        finance_bp = None
        finance_api_bp = None
        print("⚠️ finance module not found")

    # --- HUMAN RESOURCES (4 pages) ---
    try:
        from app.modules.hr import hr_bp, hr_api_bp
    except ImportError:
        hr_bp = None
        hr_api_bp = None
        print("⚠️ hr module not found")

    # --- WORKFLOW (5 pages) ---
    from app.modules.workflow import workflow_bp
    try:
        from app.modules.workflow.api import workflow_api_bp
    except ImportError:
        workflow_api_bp = None
        print("⚠️ workflow_api not found")

    # --- ADMIN (4 pages) ---
    from app.modules.admin import admin_bp
    from app.modules.admin.api import api_bp as admin_api_bp

    # --- REPORTS (3 pages) ---
    from app.modules.reports import reports_bp, api_bp

    # --- INVENTORY (minimal - API only) ---
    try:
        from app.modules.inventory import inventory_bp
    except ImportError:
        inventory_bp = None
        print("⚠️ inventory module not found")

    # ------------------------------------------------------------------
    # REGISTER BLUEPRINTS (Page Blueprints)
    # ------------------------------------------------------------------

    # AUTH
    app.register_blueprint(auth_bp)
    app.register_blueprint(auth_api_bp)  # <--- ADDED: auth API blueprint

    # DASHBOARD
    app.register_blueprint(dashboard_bp, url_prefix='/dashboard')

    # PROJECTS — Do NOT override the blueprint's internal url_prefix
    app.register_blueprint(project_bp)

    # ENGINEERING
    app.register_blueprint(engineering_bp, url_prefix='/engineering')

    # MANUFACTURING
    app.register_blueprint(manufacturing_bp, url_prefix='/manufacturing')

    # QUALITY
    app.register_blueprint(quality_bp, url_prefix='/quality')

    # SUPPLY CHAIN
    app.register_blueprint(supply_chain_bp, url_prefix='/supply-chain')

    # CRM & SALES
    app.register_blueprint(crm_bp, url_prefix='/crm')

    # CRM AI — paste-text → extract entities
    app.register_blueprint(ai_bp)

    # FINANCE
    if finance_bp:
        app.register_blueprint(finance_bp, url_prefix='/finance')

    # HR
    if hr_bp:
        app.register_blueprint(hr_bp, url_prefix='/hr')

    # WORKFLOW
    app.register_blueprint(workflow_bp, url_prefix='/workflow')

    # ADMIN
    app.register_blueprint(admin_bp, url_prefix='/admin')

    # REPORTS
    app.register_blueprint(reports_bp, url_prefix='/reports')

    # INVENTORY
    if inventory_bp:
        app.register_blueprint(inventory_bp, url_prefix='/inventory')

    # ------------------------------------------------------------------
    # REGISTER API BLUEPRINTS
    # ------------------------------------------------------------------

    app.register_blueprint(project_api_bp)
    app.register_blueprint(engineering_api_bp)
    app.register_blueprint(admin_api_bp)
    app.register_blueprint(manufacturing_api_bp)
    app.register_blueprint(supply_chain_api_bp)
    app.register_blueprint(crm_api_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(dashboard_api_bp)

    # SYNC — generic Hamkaran sync registry (POST /api/sync/<scope>)
    app.register_blueprint(sync_bp)
    print("✅ sync_bp registered")

    # GLOBAL DATE DISPLAY API — used by static/js/date-utils.js
    app.register_blueprint(date_utils_bp)

    if quality_api:
        app.register_blueprint(quality_api, url_prefix='/api/quality')
        print("✅ quality_api registered")

    if workflow_api_bp:
        app.register_blueprint(workflow_api_bp, url_prefix='/api/workflow')
        print("✅ workflow_api registered")

    if finance_api_bp:
        app.register_blueprint(finance_api_bp, url_prefix='/api/finance')
        print("✅ finance_api registered")

    if hr_api_bp:
        app.register_blueprint(hr_api_bp, url_prefix='/api/hr')
        print("✅ hr_api registered")

    print("✅ All blueprints registered")

    # ------------------------------------------------------------------
    # CONTEXT PROCESSORS
    # ------------------------------------------------------------------

    @app.context_processor
    def inject_projects():
        from sqlalchemy.sql import text
        from types import SimpleNamespace
        from flask_login import current_user

        # Public pages (login/logout) never render the project selector, so
        # don't spend a DB round-trip on them.
        if not current_user.is_authenticated:
            return {'projects': [], 'current_project': None}

        tenant_id = session.get('tenant_id', 1)
        now = time.monotonic()

        with _projects_cache_lock:
            cached = _projects_cache.get(tenant_id)
        if cached is not None and cached[0] > now:
            projects = cached[1]
        else:
            try:
                with db.engine.connect() as conn:
                    rows = conn.execute(text("""
                        SELECT ProjectID, ProjectName, ProjectCode
                        FROM t_Project
                        WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                        UNION
                        SELECT CompanyProjectID, ProjectName, ProjectNumber
                        FROM t_CompanyProject
                        WHERE (TenantID = :tenant_id OR :tenant_id = 0)
                    """), {'tenant_id': tenant_id}).fetchall()
                    projects = [{'ProjectID': row[0], 'ProjectName': row[1],
                                 'ProjectCode': row[2]} for row in rows]
                with _projects_cache_lock:
                    _projects_cache[tenant_id] = (
                        time.monotonic() + _PROJECTS_CACHE_TTL, projects
                    )
            except Exception as e:
                logger.warning("Error loading projects for tenant %s: %s", tenant_id, e)
                # Keep serving the last good list during a transient DB stall.
                projects = list(cached[1]) if cached is not None else []

        current_project_id = session.get('current_project_id', 'All')

        current_project = None
        if current_project_id != 'All':
            for p in projects:
                if p['ProjectID'] == current_project_id:
                    current_project = SimpleNamespace(
                        ProjectID=p['ProjectID'],
                        ProjectName=p['ProjectName'],
                        ProjectCode=p['ProjectCode']
                    )
                    break

        return {
            'projects': projects,
            'current_project': current_project
        }

    @app.context_processor
    def inject_template_helpers():
        return {'get_products': lambda: [], 'get_work_centers': lambda: []}

    @app.context_processor
    def inject_global_vars():
        from flask_login import current_user
        return {
            'workflow_task_count': 0,
            'user_display_name': current_user.fullname if current_user.is_authenticated else 'Guest',
            'test_var': 'HELLO',
            'session': session
        }

    # ================================================================
    # CRITICAL: REGISTER TRANSLATION CONTEXT PROCESSOR
    # ================================================================
    try:
        import app.core.translation as translation_module
        app.context_processor(translation_module.inject_translations)
    except ImportError as e:
        print(f"❌ ERROR: Could not import translation module: {e}")

        @app.context_processor
        def fallback_translations():
            return {
                'lang': 'en',
                'get_translation': lambda key, default=None: default if default is not None else key,
                'get_localized': lambda row, eng, loc, lang=None: row.get(eng, '') if row else '',
                'get_product_translation': lambda product, lang=None: product.get('descEnglish', '') if product else '',
                'get_operation_translation': lambda op, lang=None: op.get('Name', '') if op else '',
                'format_time_ago': lambda ts: str(ts) if ts else '',
                'js_translations': {}
            }
        app.context_processor(fallback_translations)
        print("✅ Fallback translation context processor registered")

    # ================================================================
    # WORKFLOW TASKS CONTEXT PROCESSOR
    # ================================================================
    def inject_workflow_tasks():
        # Legacy sidebar badge. The previous implementation queried a
        # non-existent column with sqlite-only APIs and errored on every
        # rendered page; the live badge is loaded by the workflow JS/API.
        # Keep the context variable defined without touching the DB.
        return {'workflow_task_count': 0}

    app.context_processor(inject_workflow_tasks)
    print("✅ Workflow tasks context processor registered")

    @app.context_processor
    def inject_sidebar_context():
        active_menu = None

        if request:
            endpoint = request.endpoint or ''
            path = request.path or ''

            if endpoint.startswith('dashboard') or path.startswith('/dashboard'):
                active_menu = 'dashboard'
            elif endpoint.startswith('crm') or path.startswith('/crm'):
                active_menu = 'crm'
            elif endpoint.startswith('project') or path.startswith('/project'):
                active_menu = 'projects'
            elif endpoint.startswith('engineering') or path.startswith('/engineering'):
                active_menu = 'engineering'
            elif path.startswith('/supply-chain'):
                active_menu = 'supply_chain'
            elif endpoint.startswith('manufacturing') or path.startswith('/manufacturing'):
                active_menu = 'manufacturing'
            elif endpoint.startswith('quality') or path.startswith('/quality'):
                active_menu = 'quality'
            elif path.startswith('/finance'):
                active_menu = 'finance'
            elif path.startswith('/hr'):
                active_menu = 'hr'
            elif path.startswith('/workflow'):
                active_menu = 'workflow'
            elif path.startswith('/admin'):
                active_menu = 'admin'
            elif path.startswith('/reports'):
                active_menu = 'reports'

        return {'active_menu': active_menu}

    # ================================================================
    # USER PREFERENCE LOADING HELPER
    # ================================================================

    def load_user_preferences(user_id):
        try:
            from sqlalchemy.sql import text
            with db.engine.connect() as conn:
                row = conn.execute(
                    text("""SELECT LanguageCode, DefaultCalendar
                           FROM t_Users WHERE UserID = :uid"""),
                    {'uid': user_id}
                ).fetchone()
                if row:
                    lang = row[0] or 'en'
                    cal = row[1] or ('persian' if lang == 'fa' else 'gregorian')
                    return lang, cal
        except Exception as e:
            print(f"Error loading user preferences: {e}")
        return 'en', 'gregorian'

    def set_user_session_preferences(user_id):
        lang, calendar = load_user_preferences(user_id)
        session['lang'] = lang
        session['calendar'] = calendar
        print(f"✅ User preferences loaded: lang={lang}, calendar={calendar}")
        return lang, calendar

    # ------------------------------------------------------------------
    # SIMPLE ROUTES
    # ------------------------------------------------------------------

    @app.route('/switch_language/<lang>')
    def switch_language(lang):
        session['lang'] = lang
        session['calendar'] = 'persian' if lang == 'fa' else 'gregorian'
        return redirect(request.referrer or '/')

    # =========================================================================
    # REMOVED: Duplicate /api/set-current-project route
    # =========================================================================
    # The canonical endpoint now lives in app/core/routes.py on the api_bp
    # blueprint. Having it here as well caused a route-conflict warning and
    # unpredictable behavior. Removed in v46 to enforce a single source of
    # truth.
    #
    # If you ever need to roll back, restore:
    #
    @app.route('/api/set-current-project', methods=['POST'])
    def api_set_current_project():
        data = request.get_json()
        project_id = data.get('project_id')
        if project_id is None:
            return jsonify({'status': 'error', 'message': 'Missing project_id'}), 400
        session['current_project_id'] = project_id
        session.modified = True
        print(f"DEBUG: Set session current_project_id = {project_id}")
        return jsonify({'status': 'ok'})
    # =========================================================================
    # NOTE: /api/user/projects is also defined in app/core/routes.py.
    # The version below is kept as a harmless fallback — but if you see a
    # route-conflict warning, remove this one too and rely solely on
    # app/core/routes.py.
    # =========================================================================

    @app.route('/api/user/projects', methods=['GET', 'POST'])
    def user_projects():
        if request.method == 'GET':
            return jsonify(session.get('selected_projects', []))
        data = request.get_json()
        session['selected_projects'] = data.get('projects', [])
        return jsonify({'status': 'ok'})

    # =========================================================================
    # NEW: /api/health — lightweight diagnostic endpoint
    # =========================================================================
    # The browser-console snippet you pasted (a HEAD request to the current
    # URL) was failing with "TypeError: Failed to fetch". This endpoint gives
    # you a reliable, no-auth, JSON-returning way to verify the server is
    # alive from the browser console or from curl:
    #
    #   fetch('/api/health').then(r => r.json()).then(console.log)
    #
    # It returns the current server status, session ID, and a hint about the
    # active industry so you can confirm the server is responding and sessions
    # are working.
    # =========================================================================
    @app.route('/api/health', methods=['GET', 'HEAD', 'OPTIONS'])
    def health_check():
        from flask import current_app
        return jsonify({
            'status': 'ok',
            'server': 'MRP System',
            'session_id': session.get('_id', 'no-session'),
            'session_user': session.get('user_id', 'anonymous'),
            'demo_industry': session.get('demo_industry', 'valve'),
            'tenant_id': session.get('tenant_id', 1),
            'debug': bool(current_app.debug),
            'url_map_size': len(list(current_app.url_map.iter_rules())),
        })

    @app.route('/debug-routes')
    def debug_routes():
        routes = [str(rule) for rule in app.url_map.iter_rules()]
        return jsonify(routes)

    @app.route('/test-modal')
    def test_modal():
        from flask import render_template
        return render_template('test_modal.html')

    print("✅ App created successfully!")
    return app