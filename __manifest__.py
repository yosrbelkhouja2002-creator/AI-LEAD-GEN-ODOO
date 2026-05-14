{
    'name': 'CRM Menu Override',
    'version': '1.0',
    'category': 'CRM',
    "author": "Yosr Belkhouja",
    'summary': 'Override Leads menu',
    'license': 'LGPL-3',

    'depends': [
        'crm',
        'sale_crm',
        'sale',
        'account',
        'hr',
        'crm_lead_code_update',
        'bus',  
    ],

    'data': [
        'security/ir.model.access.csv',
        'views/crm_lead_views.xml',
        'views/piste_source_view.xml',
        'views/opportunity_workflow_view.xml',
        'views/crm_lead_stage_view.xml',
        'data/crm_stage_data.xml',
        'views/crm_menu_override.xml',
        'views/crm_lead_pistes_view.xml',
        'views/action_view_pertinence.xml',
        'views/piste_token_usage_view.xml',
    ],

    'assets': {
        'web.assets_backend': [
            'crm_menu_override/static/src/js/piste_scrape_listener.js',
        ],
    },

    'installable': True,
    'auto_install': False,
}