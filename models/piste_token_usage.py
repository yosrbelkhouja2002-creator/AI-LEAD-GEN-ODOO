# -*- coding: utf-8 -*-
# =============================================================================
# Module : crm_menu_override
# Fichier : piste_token_usage.py
# Description : Journal de consommation de tokens LLM par recherche.
#               Une ligne par appel LLM N8N (Basic LLM Chain).
# =============================================================================

from odoo import models, fields, api  # type: ignore


# Tarifs USD pour 1 million de tokens (OpenAI + Gemini — mai 2026)
MODEL_PRICING = {
    'gpt-4.1-mini':     {'prompt': 0.40,  'completion': 1.60},
    'gpt-4.1':          {'prompt': 2.00,  'completion': 8.00},
    'gpt-4.1-nano':     {'prompt': 0.10,  'completion': 0.40},
    'gpt-4o-mini':      {'prompt': 0.15,  'completion': 0.60},
    'gpt-4o':           {'prompt': 2.50,  'completion': 10.00},
    'o1':               {'prompt': 15.00, 'completion': 60.00},
    'o1-mini':          {'prompt': 1.10,  'completion': 4.40},
    'o3-mini':          {'prompt': 1.10,  'completion': 4.40},
    'gemini-1.5-flash': {'prompt': 0.075, 'completion': 0.30},
    'gemini-1.5-pro':   {'prompt': 1.25,  'completion': 5.00},
    'gemini-2.0-flash': {'prompt': 0.10,  'completion': 0.40},
}


class PisteTokenUsage(models.Model):
    _name = 'piste.token.usage'
    _description = "Journal de consommation de tokens LLM"
    _order = 'create_date desc'

    source_id = fields.Many2one(
        'piste.source',
        string="Recherche",
        required=True,
        ondelete='cascade',
        index=True,
    )
    execution_id  = fields.Char(string="ID exécution N8N", index=True)
    workflow_name = fields.Char(string="Workflow N8N")
    node_name     = fields.Char(string="Node N8N")
    model         = fields.Char(string="Modèle LLM")
    provider      = fields.Selection(
        [('openai', 'OpenAI'), ('google', 'Google'), ('other', 'Autre')],
        string="Fournisseur", default='other',
    )

    prompt_tokens     = fields.Integer(string="Tokens prompt")
    completion_tokens = fields.Integer(string="Tokens completion")
    total_tokens      = fields.Integer(
        string="Total tokens",
        compute='_compute_total_tokens', store=True,
    )
    cost_usd = fields.Float(
        string="Coût (USD)",
        digits=(10, 6),
        compute='_compute_cost', store=True,
    )

    @api.depends('prompt_tokens', 'completion_tokens')
    def _compute_total_tokens(self):
        for r in self:
            r.total_tokens = (r.prompt_tokens or 0) + (r.completion_tokens or 0)

    @api.depends('model', 'prompt_tokens', 'completion_tokens')
    def _compute_cost(self):
        for r in self:
            pricing = MODEL_PRICING.get((r.model or '').lower())
            if not pricing:
                r.cost_usd = 0.0
                continue
            r.cost_usd = (
                (r.prompt_tokens or 0)     * pricing['prompt']     / 1_000_000
              + (r.completion_tokens or 0) * pricing['completion'] / 1_000_000
            )