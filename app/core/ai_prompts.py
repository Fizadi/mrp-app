"""
Prompt templates and JSON schemas for the AI text parser.
One schema per context (opportunity, customer, activity, task, quote).
"""

SYSTEM_PREAMBLE = """You are a data extraction assistant for a CRM system.

The user will paste free-form text (email, meeting notes, website content,
mixed Persian and English). Your job is to extract structured data.

RULES:
1. Output ONLY valid JSON. No markdown fences, no commentary.
2. Extract ONLY what is clearly stated. Never invent data.
3. If a field is missing, omit it (don't guess, don't use "" or "N/A").
4. Preserve original language for names, notes, subjects — do NOT translate.
5. Dates: output as ISO YYYY-MM-DD Gregorian. If the source uses Persian
   calendar (e.g. 1405/06/20), convert to Gregorian. If a date is invalid
   or ambiguous, omit it and add a warning.
6. Numbers: value amounts must be numbers, not strings. "200 million" → 200000000.
7. If the text contains multiple entities (e.g. 2 contacts), return all of them.
8. If the text suggests an update to an existing record, set intent="update".
   If it suggests creating a new record, set intent="create".
9. Never invent an opportunity name from a reason or descriptor.
   If the text contains no explicit opportunity name, leave
   "opportunity.name" empty.
10. When the text says the deal is closed/lost/won, set stage
    accordingly and put the reason in "win_loss_reason" — not
    in "opportunity.name".
11. ALWAYS add a "search_hint" field:
    - Inside "opportunity" for opportunity context.
    - Inside "company" for customer context.
    - Inside "quote" for quote context.
    A short string of distinguishing keywords (company name + any
    topic/product/person mentioned). Used to locate existing records.
    Example: "Nargan DCC valve" or "Peyma Bargh transformer".
"""


CONTEXT_SCHEMAS = {

    # -----------------------------------------------------------------------
    'opportunity': {
        'description': 'Parse text into a new/updated Opportunity + Company + Contacts + Activity.',
        'schema': """
{
  "intent": "create" | "update",
  "entities": {
    "company": {
      "name": "string",
      "phones": [{"value": "string", "type": "Main|Sales|Fax|CompanyMobile"}],
      "website": "string (URL)",
      "address": "string",
      "email": "string"
    },
    "contacts": [
      {
        "first_name": "string",
        "last_name": "string",
        "job_title": "string",
        "phones": [{"value": "string", "type": "Mobile|DirectPhone"}],
        "email": "string",
        "linkedin": "string (URL)"
      }
    ],
    "opportunity": {
      "name": "string",
      "value": number,
      "currency": "USD|IRR|EUR",
      "probability": number (0-100),
      "stage": "Prospecting|Qualification|Proposal|Negotiation|Closed Won|Closed Lost",
      "expected_close_date": "YYYY-MM-DD",
      "notes": "string",
      "contact_person": "string (primary contact name)",
      "search_hint": "string (distinguishing keywords)"
    },
    "activities": [
      {
        "activity_type": "Call|Meeting|Email|Note",
        "subject": "string",
        "activity_date": "YYYY-MM-DD",
        "reminder_date": "YYYY-MM-DD",
        "notes": "string"
      }
    ]
  },
  "warnings": ["string"]
}
""",
    },

    # -----------------------------------------------------------------------
    'customer': {
        'description': 'Parse text into a new Company (Customer). '
                       'Customer records live in t_companies and have Name, '
                       'NameFa, Address, AddressFa, Telephone, Role, Website, '
                       'Email, IsCustomer, IsSupplier. Phones are stored in a '
                       'child table (t_CompanyPhone) keyed by companyID.',
        'schema': """
{
  "intent": "create" | "update",
  "entities": {
    "company": {
      "name": "string (English or Latin name)",
      "name_fa": "string (Persian name if present, otherwise omit)",
      "phones": [
        {"value": "string", "type": "Main|Sales|Fax|CompanyMobile",
         "extension": "string (optional)", "label": "string (optional)"}
      ],
      "website": "string (URL)",
      "address": "string",
      "address_fa": "string (Persian address if present, otherwise omit)",
      "email": "string",
      "role": "string (business type / role, e.g. 'Oil & Gas Contractor')",
      "is_supplier": true | false,
      "search_hint": "string (distinguishing keywords, e.g. 'Peyma Bargh transformer')"
    },
    "contacts": [
      {
        "first_name": "string",
        "last_name": "string",
        "job_title": "string",
        "phones": [{"value": "string", "type": "Mobile|DirectPhone"}],
        "email": "string",
        "linkedin": "string (URL)"
      }
    ]
  },
  "warnings": ["string"]
}
""",
    },

    # -----------------------------------------------------------------------
    'activity': {
        'description': 'Parse text into one or more activity log entries.',
        'schema': """
{
  "intent": "create",
  "entities": {
    "activities": [
      {
        "activity_type": "Call|Meeting|Email|Note",
        "subject": "string",
        "activity_date": "YYYY-MM-DD",
        "reminder_date": "YYYY-MM-DD",
        "notes": "string",
        "opportunity_hint": "string (name of related opportunity if mentioned)"
      }
    ]
  },
  "warnings": ["string"]
}
""",
    },

    # -----------------------------------------------------------------------
    'task': {
        'description': 'Parse text into one or more tasks.',
        'schema': """
{
  "intent": "create",
  "entities": {
    "tasks": [
      {
        "subject": "string",
        "due_date": "YYYY-MM-DD",
        "priority": "Low|Medium|High",
        "notes": "string"
      }
    ]
  },
  "warnings": ["string"]
}
""",
    },

    # -----------------------------------------------------------------------
    'quote': {
        'description': (
            'Parse email/thread into a new or updated Quote: subject, currency, '
            'tax rate, valid-until date, notes, source opportunity/customer hint '
            'and optional product lines.'
        ),
        'schema': """
{
  "intent": "create" | "update",
  "entities": {
    "quote": {
      "quote_number": "string (only if explicitly mentioned)",
      "subject": "string (short English/Latin quote subject)",
      "subject_fa": "string (Persian subject if present, otherwise omit)",
      "notes": "string",
      "currency": "USD|IRR|AED|EUR (only if explicitly stated)",
      "tax_rate": number (percent, e.g. 9 for 9%),
      "valid_until": "YYYY-MM-DD",
      "opportunity_hint": "string (name/topic of the related opportunity if mentioned)",
      "customer_name": "string (customer/company name if mentioned)",
      "search_hint": "string (distinguishing keywords for finding an existing quote)"
    },
    "line_items": [
      {
        "product": "string",
        "product_id": "string (only if explicitly stated)",
        "quantity": number,
        "unit_price": number,
        "currency": "USD|IRR|AED|EUR",
        "notes": "string"
      }
    ],
    "activity": {
      "activity_type": "Call|Meeting|Email|Note",
      "subject": "string",
      "activity_date": "YYYY-MM-DD",
      "notes": "string"
    }
  },
  "warnings": ["string"]
}
""",
    },
}


FEW_SHOT = {
    'opportunity': """
EXAMPLE INPUT:
"I contacted Petrofanavr company, here is their contacts from website:
Tel: 021-88776655 (Main), 021-88776656 (Sales)
Website: petrofanavr.ir
Address: Tehran, Valiasr St.
I called Mr. Ahladi, who is sales engineer, mobile 0912-3456789.
Set a meeting on 2026-09-25 about the new ball valve project.
Budget is around 200 million tomans."

EXAMPLE OUTPUT:
{
  "intent": "create",
  "entities": {
    "company": {
      "name": "Petrofanavr",
      "phones": [
        {"value": "021-88776655", "type": "Main"},
        {"value": "021-88776656", "type": "Sales"}
      ],
      "website": "petrofanavr.ir",
      "address": "Tehran, Valiasr St."
    },
    "contacts": [
      {
        "first_name": "Ahladi",
        "job_title": "Sales Engineer",
        "phones": [{"value": "0912-3456789", "type": "Mobile"}]
      }
    ],
    "opportunity": {
      "name": "Ball Valve Project with Petrofanavr",
      "value": 200000000,
      "currency": "IRR",
      "notes": "Budget around 200 million tomans",
      "search_hint": "Petrofanavr ball valve"
    },
    "activities": [
      {
        "activity_type": "Meeting",
        "subject": "Meeting with Mr. Ahladi",
        "activity_date": "2026-09-25",
        "notes": "About the new ball valve project"
      }
    ]
  },
  "warnings": []
}
""",

    'customer': """
EXAMPLE INPUT:
"Peyma Bargh — transformer manufacturing, Tehran. Main: 021-88776600.
Website peymabargh.ir, email info@peymabargh.ir.
Contact: Mr. Rezaei, procurement manager, mobile 0912-5551234.
We supply them control valves. Also register as supplier, they can
supply us with copper windings."

EXAMPLE OUTPUT:
{
  "intent": "create",
  "entities": {
    "company": {
      "name": "Peyma Bargh",
      "phones": [
        {"value": "021-88776600", "type": "Main"}
      ],
      "website": "peymabargh.ir",
      "address": "Tehran",
      "email": "info@peymabargh.ir",
      "role": "Transformer manufacturing",
      "is_supplier": true,
      "search_hint": "Peyma Bargh transformer copper windings"
    },
    "contacts": [
      {
        "first_name": "Rezaei",
        "job_title": "Procurement Manager",
        "phones": [{"value": "0912-5551234", "type": "Mobile"}]
      }
    ]
  },
  "warnings": []
}
""",

    'quote': """
EXAMPLE INPUT:
"Please prepare a quote for SheedSun Co. for the 5 MW solar plant project.
Valid until 2026-12-15. Currency IRR, VAT 9%.
Supply 1200 mono solar panels, 600 string inverters and 1 transformer.
Notes: Delivery to_site in 45 days, warranty 10 years."

EXAMPLE OUTPUT:
{
  "intent": "create",
  "entities": {
    "quote": {
      "subject": "5 MW Solar Plant Package",
      "currency": "IRR",
      "tax_rate": 9,
      "valid_until": "2026-12-15",
      "notes": "Delivery on site in 45 days, warranty 10 years",
      "opportunity_hint": "5 MW solar plant",
      "customer_name": "SheedSun Co.",
      "search_hint": "SheedSun 5 MW solar plant"
    },
    "line_items": [
      {"product": "mono solar panel", "quantity": 1200},
      {"product": "string inverter", "quantity": 600},
      {"product": "transformer", "quantity": 1}
    ]
  },
  "warnings": []
}
""",
}


def build_prompt(context, user_text):
    ctx = CONTEXT_SCHEMAS[context]
    few_shot = FEW_SHOT.get(context, '')

    system_prompt = f"""{SYSTEM_PREAMBLE}

TASK: {ctx['description']}

OUTPUT JSON SCHEMA (follow exactly):
{ctx['schema']}

{few_shot}
"""

    user_prompt = f"""Extract structured CRM data from the following text.
Respond with JSON only.

--- BEGIN TEXT ---
{user_text}
--- END TEXT ---"""

    return system_prompt, user_prompt


# ============================================================================
# MRP SHORTAGE EXPLANATION — prompt builder
# ============================================================================
def build_mrp_shortage_prompt(product_name, exception_types, demand_sources,
                              supply_summary, netting, lang='en'):
    """Build (system_prompt, user_prompt) for AI MRP shortage explanation."""
    demand_lines = []
    for ds in (demand_sources or [])[:5]:
        demand_lines.append(
            f"  - {ds.get('type', '')}: {ds.get('detail', '')} — qty {ds.get('qty', 0)}"
        )
    demand_text = '\n'.join(demand_lines) if demand_lines else '  (no demand sources)'

    exceptions_str = ', '.join(exception_types) if exception_types else 'none'

    lang_note = ''
    if lang == 'fa':
        lang_note = ('\n\nIMPORTANT: All text values in the JSON must be in Persian '
                     '(Farsi) — the user is Iranian.')

    system_prompt = (
        'You are an MRP (Material Requirements Planning) analyst for a solar power '
        'EPC company. Explain shortages concisely and give concrete, actionable '
        'recommendations. Always respond with valid JSON only.'
    )

    user_prompt = f"""Analyze this MRP shortage and provide:

1. "explanation" — 2-3 sentences explaining WHY there is a shortage (demand vs. supply, timing)
2. "actions" — array of 3 concrete recommended actions (quantities, dates, supplier actions)

DATA:
Product: {product_name}
Exceptions: {exceptions_str}

Demand sources:
{demand_text}

Supply:
  - On hand: {supply_summary.get('on_hand', 0)} units
  - Open POs: {supply_summary.get('open_po_qty', 0)} units
  - Production orders: {supply_summary.get('production_qty', 0)} units

Netting:
  - Gross demand: {netting.get('gross_demand', 0)}
  - Net requirement: {netting.get('net_requirement', 0)}
  - Safety stock: {netting.get('safety_stock', 0)}
  - Order by: {netting.get('release_date', 'unknown')}
  - Required by: {netting.get('receipt_date', 'unknown')}

Respond ONLY with valid JSON in this exact format:
{{
  "explanation": "2-3 sentences explaining the shortage",
  "actions": [
    "Action 1 — concrete recommendation with quantity and date",
    "Action 2 — second recommendation",
    "Action 3 — third recommendation"
  ]
}}{lang_note}"""

    return system_prompt, user_prompt