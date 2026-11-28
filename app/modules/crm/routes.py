from flask import render_template
from flask_login import login_required
from . import crm_bp
from app.core.permissions import require_permission, require_module

@crm_bp.route('/opportunities')
@login_required
@require_module('crm')
@require_permission('SALES_VIEW')
def opportunities():
    return render_template('crm/opportunities.html')

@crm_bp.route('/opportunity/<string:opportunity_id>')
@login_required
@require_module('crm')
@require_permission('SALES_VIEW')
def opportunity_detail(opportunity_id):
    return render_template('crm/opportunity_detail.html', opportunity_id=opportunity_id)

# =====================================================
# NEW ROUTES FOR CRM MODULE
# =====================================================

@crm_bp.route('/quotes')
@login_required
@require_module('crm')
@require_permission('SALES_VIEW')
def quotes():
    """Quotes listing page"""
    return render_template('crm/quotes.html')

@crm_bp.route('/quote/<string:quote_id>')
@login_required
@require_module('crm')
@require_permission('SALES_VIEW')
def quote_detail(quote_id):
    """Quote detail page"""
    return render_template('crm/quote_detail.html', quote_id=quote_id)

@crm_bp.route('/quote/<string:quote_id>/print')
@login_required
@require_module('crm')
@require_permission('SALES_VIEW')
def quote_print(quote_id):
    """Standalone, print-ready/PDF quotation with tenant branding."""
    return render_template('crm/quote_print.html', quote_id=quote_id)

@crm_bp.route('/customer-pricing')
@login_required
@require_module('crm')
@require_permission('SALES_VIEW')
def customer_pricing():
    """Customer price overrides management page"""
    return render_template('crm/customer_pricing.html')

@crm_bp.route('/sales-dashboard')
@login_required
@require_module('crm')
@require_permission('SALES_VIEW')
def sales_dashboard():
    """Sales executive dashboard"""
    return render_template('crm/sales_dashboard.html')

@crm_bp.route('/customers')
@login_required
@require_module('crm')
@require_permission('SALES_VIEW')
def customers():
    """Customer master list page"""
    return render_template('crm/customers.html')

@crm_bp.route('/activities')
@login_required
@require_module('crm')
@require_permission('SALES_VIEW')
def activities():
    """Activity log across all opportunities"""
    return render_template('crm/activities.html')

@crm_bp.route('/forecast')
@login_required
@require_module('crm')
@require_permission('SALES_VIEW')
def forecast():
    """Sales forecast page"""
    return render_template('crm/forecast.html')