# -*- coding: utf-8 -*-
# =============================================================================
# Module : crm_menu_override
# Fichier : models/piste_source.py
# Description : Veille commerciale — mots-clés manuels ET/OU phrase libre (LLM)
#               La phrase libre génère automatiquement les mots-clés via N8N/LLM.
#               Le commercial modifie directement les mots-clés — pas de bouton validation.
# =============================================================================

from odoo import models, fields, api
from odoo.exceptions import ValidationError
import re
import requests
import json
import logging
from datetime import datetime, date, timedelta
import markupsafe

_logger = logging.getLogger(__name__)

REGION_COUNTRIES = {
    'Europe': ['FR', 'DE', 'ES', 'IT', 'PT', 'BE', 'NL', 'LU', 'CH', 'AT', 'PL', 'CZ', 'SK', 'HU', 'RO', 'BG', 'HR', 'SI', 'RS', 'GR', 'SE', 'NO', 'DK', 'FI', 'IE', 'GB', 'IS', 'LT', 'LV', 'EE', 'AL', 'BA', 'ME', 'MK', 'MD', 'UA', 'BY', 'RU', 'TR', 'CY', 'MT', 'LI', 'MC', 'SM', 'VA', 'AD'],
    'Africa': ['MA', 'DZ', 'TN', 'LY', 'EG', 'SD', 'ET', 'NG', 'GH', 'CI', 'SN', 'CM', 'KE', 'TZ', 'UG', 'RW', 'ZA', 'ZW', 'ZM', 'AO', 'MZ', 'MG', 'MU', 'CD', 'CG', 'GA', 'BJ', 'TG', 'BF', 'ML', 'NE', 'TD', 'MR', 'SO', 'DJ', 'ER', 'SS', 'CF', 'GN', 'GW', 'SL', 'LR', 'GM', 'CV', 'ST', 'GQ', 'BI', 'MW', 'LS', 'SZ', 'NA', 'BW', 'KM', 'SC'],
    'America': ['US', 'CA', 'MX', 'BR', 'AR', 'CL', 'CO', 'PE', 'VE', 'EC', 'BO', 'PY', 'UY', 'GY', 'SR', 'GT', 'HN', 'SV', 'NI', 'CR', 'PA', 'CU', 'DO', 'HT', 'JM', 'TT', 'BB', 'LC', 'VC', 'GD', 'AG', 'DM', 'KN', 'BS', 'BZ'],
    'Asia': ['CN', 'JP', 'KR', 'IN', 'PK', 'BD', 'LK', 'NP', 'MM', 'TH', 'VN', 'KH', 'LA', 'MY', 'SG', 'ID', 'PH', 'TW', 'HK', 'MO', 'MN', 'KZ', 'UZ', 'TM', 'KG', 'TJ', 'AF', 'AZ', 'GE', 'AM'],
    'Oceania': ['AU', 'NZ', 'PG', 'FJ', 'SB', 'VU', 'WS', 'TO', 'KI', 'FM', 'MH', 'PW', 'NR', 'TV', 'CK', 'NU', 'WF', 'PF', 'NC'],
    'Middle East': ['SA', 'AE', 'QA', 'KW', 'BH', 'OM', 'YE', 'IQ', 'IR', 'SY', 'LB', 'JO', 'PS'],
}

EMAIL_REGEX = re.compile(r'^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$')


class PisteKeyword(models.Model):
    _name = 'piste.keyword'
    _description = 'Mot-clé de veille'
    name = fields.Char(string="Mot-clé", required=True)


class PisteRegion(models.Model):
    _name = 'piste.region'
    _description = 'Région géographique'
    name = fields.Char(string="Région", required=True)
    country_group_name = fields.Char(string="Nom du groupe Odoo")


class PisteEmail(models.Model):
    _name = 'piste.email'
    _description = 'Adresse email de notification'
    _rec_name = 'email'
    email = fields.Char(string="Email", required=True)

    @api.constrains('email')
    def _check_email(self):
        for rec in self:
            if not EMAIL_REGEX.match(rec.email):
                raise ValidationError(f"L'adresse '{rec.email}' est invalide.")

    def name_get(self):
        return [(rec.id, rec.email) for rec in self]


class PisteSource(models.Model):
    _name = 'piste.source'
    _description = 'Veille commerciale'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _rec_name = 'name'
    _order = 'name'

    # =========================================================================
    # IDENTIFICATION
    # =========================================================================
    name = fields.Char(string="Nom de la veille", required=True)
    description = fields.Text(string="Description / Notes")
    active = fields.Boolean(string="Actif", default=True)
    
    # =========================================================================
    # ÉTAT SCRAPING (Temps réel) - CORRIGÉ : DANS LA CLASSE PisteSource
    # =========================================================================
    is_scraping = fields.Boolean(string="Scraping en cours", default=False)
    scrape_in_progress = fields.Boolean(string="Scraping en cours (legacy)", default=False)

    # =========================================================================
    # RECHERCHE — PHRASE LIBRE + MOTS-CLÉS
    # =========================================================================

    search_mode = fields.Selection(
        [
            ('keywords', 'Mots-clés manuels'),
            ('phrase',   'Phrase '),
        ],
        string="Mode de recherche",
        required=True,
        default='keywords',
        help=(
            "Mots-clés manuels : saisissez directement vos mots-clés.\n"
            "Phrase libre : décrivez votre besoin en langage naturel, "
            "le LLM proposera les mots-clés correspondants."
        ),
    )

    search_phrase = fields.Text(
        string="Phrase de recherche",
        help=(
            "Décrivez en langage naturel ce que vous cherchez. "
            "Cliquez sur 'Extraire les mots-clés' pour que le LLM "
            "remplisse automatiquement les mots-clés ci-dessous."
        ),
    )

    # Mots-clés : alimentés manuellement OU automatiquement via le LLM
    keywords_required_ids = fields.Many2many(
        'piste.keyword',
        string="Mots-clés",
        help=(
            "Mots-clés utilisés pour le scraping. "
            "Peuvent être saisis manuellement ou extraits depuis la phrase de recherche."
        ),
    )

    @api.constrains('keywords_required_ids', 'search_mode', 'search_phrase')
    def _check_search_config(self):
        for rec in self:
            if rec.search_mode == 'keywords' and not rec.keywords_required_ids:
                raise ValidationError(
                    "Veuillez renseigner au moins un mot-clé pour démarrer la veille."
                )
            if rec.search_mode == 'phrase' and not rec.search_phrase:
                raise ValidationError(
                    "Veuillez renseigner une phrase de recherche."
                )

    # =========================================================================
    # ACTION : EXTRACTION LLM DES MOTS-CLÉS DEPUIS LA PHRASE
    # =========================================================================
    def action_extract_keywords(self):
        """
        Appelle le webhook N8N dédié à l'extraction de mots-clés.
        N8N appelle le LLM, retourne {"keywords": ["GED", "dématérialisation", ...]},
        et Odoo les enregistre dans keywords_required_ids.
        """
        self.ensure_one()

        if not self.search_phrase or not self.search_phrase.strip():
            raise ValidationError(
                "Veuillez d'abord saisir une phrase de recherche avant d'extraire les mots-clés."
            )

        # URL webhook mise à jour
        n8n_extract_url = "http://localhost:5678/webhook/770cdad1-0e38-4fbc-b54f-8d0a394961e2"

        try:
            response = requests.post(
                n8n_extract_url,
                headers={'Content-Type': 'application/json'},
                json={'source_id': self.id, 'search_phrase': self.search_phrase},
                timeout=30,
            )
            response.raise_for_status()
            resp_json = response.json()

        except requests.exceptions.ConnectionError:
            raise ValidationError(
                f"Impossible de contacter N8N pour l'extraction.\n"
                f"Vérifiez que N8N est démarré à : {n8n_extract_url}"
            )
        except requests.exceptions.Timeout:
            raise ValidationError("Timeout : le LLM n'a pas répondu à temps (30s).")
        except requests.exceptions.RequestException as e:
            raise ValidationError(f"Erreur réseau : {str(e)}")
        except json.JSONDecodeError:
            raise ValidationError(
                f"Réponse N8N invalide (non-JSON) :\n{response.text[:300]}"
            )

        # N8N doit retourner : {"keywords": ["GED", "dématérialisation", "collectivité"]}
        raw_keywords = resp_json.get('keywords', [])
        if not raw_keywords or not isinstance(raw_keywords, list):
            raise ValidationError(
                "N8N n'a retourné aucun mot-clé.\n"
                "Vérifiez le workflow d'extraction et réessayez."
            )

        # Création ou récupération des enregistrements piste.keyword
        keyword_ids = []
        for kw_name in raw_keywords:
            kw_name = kw_name.strip()
            if not kw_name:
                continue
            existing = self.env['piste.keyword'].search([('name', '=ilike', kw_name)], limit=1)
            if existing:
                keyword_ids.append(existing.id)
            else:
                new_kw = self.env['piste.keyword'].create({'name': kw_name})
                keyword_ids.append(new_kw.id)

        self.write({
            'keywords_required_ids': [(6, 0, keyword_ids)],
        })

                # ... tout votre code existant reste identique ...
        
        self.message_post(
            body=markupsafe.Markup(
                f"<b>Mots-clés extraits </b><br/>"
                f"Phrase : <i>{self.search_phrase}</i><br/>"
                f"Mots-clés proposés : <b>{', '.join(raw_keywords)}</b><br/>"
                f"<i>Vérifiez et ajustez si besoin, puis lancez le scraping.</i>"
            ),
            message_type='notification',
            subtype_xmlid='mail.mt_note',
        )

        # 🔥 REMPLACER CE RETURN :
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'piste.source',
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'current',  # Remplace la vue actuelle sans popup
        }

    # =========================================================================
    # CONFIGURATION LLM - 5 CRITÈRES AVEC POIDS (TOTAL = 100%)
    # =========================================================================
    poids_total = fields.Integer(
        string="Total des poids (%)",
        compute='_compute_poids_total',
        store=False,
    )

    # 1. Savoir-faire / Adéquation métier
    critere_savoir_desc    = fields.Text()
    critere_savoir_forte   = fields.Char()
    critere_savoir_poids   = fields.Integer(default=20)

    # 2. Potentiel client / Récurrence
    critere_potentiel_desc  = fields.Text()
    critere_potentiel_forte = fields.Char()
    critere_potentiel_poids = fields.Integer(default=20)

    # 3. Chiffre d'affaires
    critere_ca_desc   = fields.Text()
    critere_ca_forte  = fields.Char()
    critere_ca_poids  = fields.Integer(default=20)

    # 4. Durée du projet
    critere_duree_desc  = fields.Text()
    critere_duree_forte = fields.Char()
    critere_duree_poids = fields.Integer(default=20)

    # 5. Délai de réponse
    critere_delai_desc  = fields.Text()
    critere_delai_forte = fields.Char()
    critere_delai_poids = fields.Integer(default=20)

    # =========================================================================
    # PLATEFORMES
    # =========================================================================
    platform_achatpublic     = fields.Boolean(string="Achatpublic")
    platform_francemarches   = fields.Boolean(string="France Marchés")
    platform_awsolutions     = fields.Boolean(string="AW Solutions")
    platform_doubletrade     = fields.Boolean(string="DoubleTrade")
    platform_marchespublics  = fields.Boolean(string="MarchesPublics")
    platform_marchessecurise = fields.Boolean(string="Marchés Sécurisés")
    platform_boamp           = fields.Boolean(string="BOAMP")

    # =========================================================================
    # CRITÈRES COMMERCIAUX
    # =========================================================================
    budget_min      = fields.Integer(string="Budget minimum (€)")
    budget_max      = fields.Integer(string="Budget maximum (€)")
    duration_short  = fields.Boolean(string="Court terme (< 3 mois)")
    duration_medium = fields.Boolean(string="Moyen terme (3-6 mois)")
    duration_long   = fields.Boolean(string="Long terme (6+ mois)")
    client_pme      = fields.Boolean(string="PME / Startups")
    client_large    = fields.Boolean(string="Grande entreprise")

    # =========================================================================
    # LOCALISATION
    # =========================================================================
    geo_zone_region_ids = fields.Many2many('piste.region', string="Régions ciblées")

    geo_zones = fields.Many2many(
        'res.country', 'piste_source_country_rel',
        'source_id', 'country_id', string="Pays ciblés"
    )

    geo_zone_allowed_country_ids = fields.Many2many(
        'res.country', 'piste_source_allowed_country_rel',
        'source_id', 'country_id',
        string="Pays autorisés",
        compute='_compute_geo_zone_allowed_country_ids',
        store=True,
    )

    @api.depends('geo_zone_region_ids')
    def _compute_geo_zone_allowed_country_ids(self):
        all_countries = self.env['res.country'].search([])
        for rec in self:
            if not rec.geo_zone_region_ids:
                rec.geo_zone_allowed_country_ids = all_countries
                continue
            region_names = [r.country_group_name for r in rec.geo_zone_region_ids if r.country_group_name]
            if not region_names:
                rec.geo_zone_allowed_country_ids = all_countries
                continue
            all_codes = []
            for rname in region_names:
                all_codes += REGION_COUNTRIES.get(rname, [])
            rec.geo_zone_allowed_country_ids = self.env['res.country'].search([
                ('code', 'in', list(set(all_codes)))
            ])

    @api.onchange('geo_zone_region_ids')
    def _onchange_geo_zone_region_ids(self):
        self._compute_geo_zone_allowed_country_ids()
        if self.geo_zones:
            self.geo_zones = self.geo_zones.filtered(lambda c: c in self.geo_zone_allowed_country_ids)

    # =========================================================================
    # GESTION DES POIDS
    # =========================================================================
    @api.depends(
        'critere_savoir_poids', 'critere_potentiel_poids',
        'critere_ca_poids', 'critere_duree_poids', 'critere_delai_poids'
    )
    def _compute_poids_total(self):
        for rec in self:
            rec.poids_total = sum([
                rec.critere_savoir_poids or 0,
                rec.critere_potentiel_poids or 0,
                rec.critere_ca_poids or 0,
                rec.critere_duree_poids or 0,
                rec.critere_delai_poids or 0,
            ])

    @api.constrains(
        'critere_savoir_poids', 'critere_potentiel_poids',
        'critere_ca_poids', 'critere_duree_poids', 'critere_delai_poids'
    )
    def _check_poids_total_100(self):
        for rec in self:
            total = sum([
                rec.critere_savoir_poids or 0,
                rec.critere_potentiel_poids or 0,
                rec.critere_ca_poids or 0,
                rec.critere_duree_poids or 0,
                rec.critere_delai_poids or 0,
            ])
            if total != 100:
                raise ValidationError(
                    f"Le total des poids doit être exactement 100%.\n"
                    f"Actuellement : {total}%\n\nVeuillez ajuster vos 5 critères."
                )

    # =========================================================================
    # PLANIFICATION
    # =========================================================================
    automation_type = fields.Selection(
        [('manual', 'Manuel'), ('auto', 'Automatique')],
        string="Planification", required=True, default='manual'
    )
    auto_frequency = fields.Selection([
        ('daily', 'Chaque jour'), ('weekly', 'Chaque semaine'), ('custom', 'Personnalisée'),
    ], string="Fréquence")
    auto_date_start = fields.Date(string="Date de début")
    auto_date_end   = fields.Date(string="Date de fin")
    auto_time = fields.Selection([
        (f'{h:02d}:00', f'{h:02d}:00') for h in range(24)
    ], string="Heure", default='08:00')
    custom_interval = fields.Integer(string="Intervalle", default=1)
    custom_interval_unit = fields.Selection([
        ('hours', 'Heure(s)'), ('days', 'Jour(s)'), ('weeks', 'Semaine(s)'), ('months', 'Mois'),
    ], string="Unité", default='days')

    # =========================================================================
    # NOTIFICATIONS
    # =========================================================================
    notify_odoo      = fields.Boolean(string="Notification Odoo", default=True)
    notify_email     = fields.Boolean(string="Notification email", default=False)
    notify_email_ids = fields.Many2many('piste.email', string="Destinataires")

    # =========================================================================
    # COMPTEURS & SMART BUTTONS
    # =========================================================================
    offer_ids        = fields.One2many('piste.offer', 'source_id', string='Offres')
    offer_count      = fields.Integer(
        string="Nombre d'offres",
        compute='_compute_offer_count',
        store=True
    )
    crm_lead_count   = fields.Integer(
        string="Pistes trouvées",
        compute='_compute_crm_lead_count',
        store=False
    )
    last_search_date = fields.Datetime(string="Dernière recherche")
# =========================================================================
    # CONSOMMATION TOKENS LLM (alimenté par N8N via /api/piste/token_usage)
    # =========================================================================
    token_usage_ids = fields.One2many(
        'piste.token.usage', 'source_id',
        string="Détail des appels LLM",
    )
    token_usage_count = fields.Integer(
        string="Nb appels LLM",
        compute='_compute_token_totals', store=True,
    )
    total_prompt_tokens = fields.Integer(
        string="Tokens prompt",
        compute='_compute_token_totals', store=True,
    )
    total_completion_tokens = fields.Integer(
        string="Tokens completion",
        compute='_compute_token_totals', store=True,
    )
    total_tokens = fields.Integer(
        string="Total tokens",
        compute='_compute_token_totals', store=True,
    )
    total_cost_usd = fields.Float(
        string="Coût total (USD)",
        digits=(10, 4),
        compute='_compute_token_totals', store=True,
    )

    @api.depends(
        'token_usage_ids.prompt_tokens',
        'token_usage_ids.completion_tokens',
        'token_usage_ids.cost_usd',
    )
    def _compute_token_totals(self):
        for source in self:
            usages = source.token_usage_ids
            source.token_usage_count       = len(usages)
            source.total_prompt_tokens     = sum(usages.mapped('prompt_tokens'))
            source.total_completion_tokens = sum(usages.mapped('completion_tokens'))
            source.total_tokens            = sum(usages.mapped('total_tokens'))
            source.total_cost_usd          = sum(usages.mapped('cost_usd'))

    def action_view_token_usage(self):
        """Smart button — ouvre le détail des appels LLM."""
        self.ensure_one()
        return {
            'type':      'ir.actions.act_window',
            'name':      f"Consommation LLM — {self.name}",
            'res_model': 'piste.token.usage',
            'view_mode': 'tree,form,pivot,graph',
            'domain':    [('source_id', '=', self.id)],
            'context':   {'default_source_id': self.id},
        }
    @api.depends('offer_ids')
    def _compute_offer_count(self):
        for source in self:
            source.offer_count = len(source.offer_ids)

    def _compute_crm_lead_count(self):
        lead_data = self.env['crm.lead'].read_group(
            domain=[('piste_source_id', 'in', self.ids)],
            fields=['piste_source_id'],
            groupby=['piste_source_id'],
        )
        counts = {d['piste_source_id'][0]: d['piste_source_id_count'] for d in lead_data}
        for source in self:
            source.crm_lead_count = counts.get(source.id, 0)

    # =========================================================================
    # CRON METHODS
    # =========================================================================
    def _cron_name(self):
        return f'Veille N8N – {self.name} [{self.id}]'

    def _get_cron_interval(self):
        if self.auto_frequency == 'daily':
            return 1, 'days'
        elif self.auto_frequency == 'weekly':
            return 7, 'days'
        elif self.auto_frequency == 'custom':
            interval = self.custom_interval or 1
            unit = self.custom_interval_unit or 'days'
            if unit == 'weeks':
                interval *= 7
                unit = 'days'
            return interval, unit
        return 1, 'days'

    def _create_or_update_cron(self):
        self.ensure_one()
        if self.automation_type != 'auto':
            self._delete_cron()
            return
        hour = int((self.auto_time or '08:00').split(':')[0])
        nextcall = datetime.combine(
            self.auto_date_start or date.today(), datetime.min.time()
        ).replace(hour=hour, minute=0, second=0)
        now = datetime.now()
        if nextcall < now:
            nextcall = now.replace(hour=hour, minute=0, second=0, microsecond=0)
            if nextcall < now:
                nextcall += timedelta(days=1)
        interval_number, interval_type = self._get_cron_interval()
        cron_vals = {
            'name': self._cron_name(),
            'model_id': self.env['ir.model']._get('piste.source').id,
            'state': 'code',
            'code': f"model.browse({self.id}).action_run_scrape()",
            'interval_number': interval_number,
            'interval_type': interval_type,
            'nextcall': nextcall,
            'numbercall': -1,
            'active': True,
            'user_id': self.env.ref('base.user_root').id,
        }
        existing = self.env['ir.cron'].sudo().search([('name', '=', self._cron_name())], limit=1)
        if existing:
            existing.sudo().write(cron_vals)
        else:
            self.env['ir.cron'].sudo().create(cron_vals)

    def _delete_cron(self):
        cron = self.env['ir.cron'].sudo().search([('name', '=', self._cron_name())], limit=1)
        if cron:
            try:
                self.env.cr.execute("UPDATE ir_cron SET active = false WHERE id = %s", (cron.id,))
                _logger.info("Cron désactivé (SQL) : %s", self._cron_name())
            except Exception as e:
                _logger.warning("Impossible de désactiver le cron '%s' : %s", self._cron_name(), str(e))

    def _disable_orphan_cron(self):
        """Désactive les crons orphelins liés à cette source"""
        try:
            # En Odoo 17, le code est dans ir_act_server, pas ir_cron directement
            # On cherche par le nom du cron qui contient l'ID
            cron_name_pattern = f"%[{self.id}]%"
            crons = self.env['ir.cron'].sudo().search([
                ('name', 'like', cron_name_pattern)
            ])
            if crons:
                crons.write({'active': False})
                _logger.info("Cron(s) orphelin(s) désactivé(s) pour piste.source ID %s", self.id)
        except Exception as e:
            _logger.warning("Impossible de désactiver les crons orphelins ID %s : %s", self.id, str(e))
    # =========================================================================
    # OVERRIDES
    # =========================================================================
    def create(self, vals):
        record = super().create(vals)
        record._create_or_update_cron()
        return record

    def write(self, vals):
        res = super().write(vals)
        planning_fields = {
            'automation_type', 'auto_frequency', 'auto_date_start',
            'auto_date_end', 'auto_time', 'custom_interval',
            'custom_interval_unit', 'name',
        }
        if planning_fields.intersection(vals.keys()):
            for rec in self:
                rec._create_or_update_cron()
        return res

    def unlink(self):
        for rec in self:
            rec._delete_cron()
        return super().unlink()

    # =========================================================================
    # SCRAPING N8N - CORRIGÉ AVEC GESTION TEMPS RÉEL
    # =========================================================================
    def action_run_scrape(self):
        """
        Lance le scraping N8N avec indication temps réel.
        """
        self.ensure_one()
        
        # 🔥 MARQUER COMME EN COURS (début)
        self.sudo().write({'is_scraping': True, 'scrape_in_progress': True})

        # GARDE 1 : enregistrement supprimé
        if not self.exists():
            _logger.warning("piste.source(%s) n'existe plus — cron orphelin désactivé", self.id)
            self._disable_orphan_cron()
            self.sudo().write({'is_scraping': False, 'scrape_in_progress': False})
            return

        # GARDE 2 : scraping déjà en cours
        if self.scrape_in_progress and not self.is_scraping:  # État incohérent
            _logger.warning("Scraping déjà en cours pour %s", self.name)
            if self.notify_odoo:
                self.message_post(
                    body=markupsafe.Markup(
                        "<b>Scraping ignoré</b> — Un scraping est déjà en cours pour cette veille."
                    ),
                    message_type='notification', subtype_xmlid='mail.mt_note',
                )
            self.sudo().write({'is_scraping': False, 'scrape_in_progress': False})
            return

        # GARDE 3 : date de fin dépassée
        if self.automation_type == 'auto' and self.auto_date_end and date.today() > self.auto_date_end:
            if self.notify_odoo:
                self.message_post(
                    body=markupsafe.Markup(
                        f"<b>Veille terminée</b> — Date de fin dépassée (<b>{self.auto_date_end}</b>)."
                    ),
                    message_type='notification', subtype_xmlid='mail.mt_note',
                )
            self._delete_cron()
            self.sudo().write({'is_scraping': False, 'scrape_in_progress': False})
            return

        # GARDE 4 : pas de mots-clés (SEULE VÉRIFICATION NÉCESSAIRE)
        if not self.keywords_required_ids:
            if self.notify_odoo:
                self.message_post(
                    body=markupsafe.Markup(
                        "<b>Scraping annulé</b> — Aucun mot-clé configuré.<br/>"
                        "Saisissez des mots-clés manuellement <b>ou</b> renseignez une phrase "
                        "et cliquez sur <b>Extraire les mots-clés</b>."
                    ),
                    message_type='notification', subtype_xmlid='mail.mt_note',
                )
            self.sudo().write({'is_scraping': False, 'scrape_in_progress': False})
            return

        # GARDE 5 : aucune plateforme
        plateformes_actives = [
            label for label, actif in {
                'Achatpublic':       self.platform_achatpublic,
                'France Marchés':    self.platform_francemarches,
                'AW Solutions':      self.platform_awsolutions,
                'DoubleTrade':       self.platform_doubletrade,
                'MarchesPublics':    self.platform_marchespublics,
                'Marchés Sécurisés': self.platform_marchessecurise,
                'BOAMP':             self.platform_boamp,
            }.items() if actif
        ]
        if not plateformes_actives:
            if self.notify_odoo:
                self.message_post(
                    body=markupsafe.Markup(
                        "<b>Scraping annulé</b> — Aucune plateforme sélectionnée."
                    ),
                    message_type='notification', subtype_xmlid='mail.mt_note',
                )
            self.sudo().write({'is_scraping': False, 'scrape_in_progress': False})
            return

        # ── Préparation ──────────────────────────────────────────────────────
        n8n_webhook_url = "http://localhost:5678/webhook/piste-run"
        mots_cles = ', '.join(self.keywords_required_ids.mapped('name'))

        if self.notify_odoo:
            self.message_post(
                body=markupsafe.Markup(
                    f"<b>Scraping démarré</b><br/>"
                    f"Mode : <b>{'Phrase libre' if self.search_mode == 'phrase' else 'Mots-clés manuels'}</b><br/>"
                    + (f"Phrase : <i>{self.search_phrase}</i><br/>" if self.search_phrase else "")
                    + f"Mots-clés : <b>{mots_cles}</b><br/>"
                    + f"Plateformes : <b>{', '.join(plateformes_actives)}</b>"
                ),
                message_type='notification', subtype_xmlid='mail.mt_note',
            )

        poids_list = [
            self.critere_savoir_poids or 0,
            self.critere_potentiel_poids or 0,
            self.critere_ca_poids or 0,
            self.critere_duree_poids or 0,
            self.critere_delai_poids or 0,
        ]
        criteres_config = [
            (1, 'Savoir-faire / Adéquation métier',  self.critere_savoir_desc,    self.critere_savoir_forte,    poids_list[0]),
            (2, 'Potentiel client / Récurrence',      self.critere_potentiel_desc, self.critere_potentiel_forte, poids_list[1]),
            (3, "Chiffre d'affaires",                 self.critere_ca_desc,        self.critere_ca_forte,        poids_list[2]),
            (4, 'Durée du projet',                    self.critere_duree_desc,     self.critere_duree_forte,     poids_list[3]),
            (5, 'Délai de réponse',                   self.critere_delai_desc,     self.critere_delai_forte,     poids_list[4]),
        ]
        criteres_ia = [
            {
                'numero': num, 'nom': nom,
                'description': desc or '',
                'pertinence_forte_si': forte or '',
                'poids_pourcent': poids,
            }
            for num, nom, desc, forte, poids in criteres_config if desc or forte
        ]

        # ── Payload — rétrocompatible avec le workflow N8N existant ──────────
        payload = {
            'id': self.id,
            'name': self.name,
            # Toujours présent — mots-clés (manuels ou extraits par LLM)
            'keywords_required': self.keywords_required_ids.mapped('name'),
            # Phrase disponible pour le contexte LLM côté N8N
            'search_phrase': self.search_phrase or '',
            'search_mode': self.search_mode,
            'platforms': {
                'achatpublic':     self.platform_achatpublic,
                'francemarches':   self.platform_francemarches,
                'awsolutions':     self.platform_awsolutions,
                'doubletrade':     self.platform_doubletrade,
                'marchespublics':  self.platform_marchespublics,
                'marchessecurise': self.platform_marchessecurise,
                'boamp':           self.platform_boamp,
            },
            'budget_min': self.budget_min,
            'budget_max': self.budget_max,
            'geo_zones':   [c.code for c in self.geo_zones],
            'geo_regions': [r.name for r in self.geo_zone_region_ids],
            'automation': {
                'type':       self.automation_type,
                'frequency':  self.auto_frequency,
                'date_start': str(self.auto_date_start) if self.auto_date_start else None,
                'date_end':   str(self.auto_date_end)   if self.auto_date_end   else None,
                'time':       self.auto_time,
            },
            'notifications': {
                'odoo':        self.notify_odoo,
                'email':       self.notify_email,
                'emails_list': [e.email for e in self.notify_email_ids],
            },
            'filtres': {
                'duration_short':  self.duration_short,
                'duration_medium': self.duration_medium,
                'duration_long':   self.duration_long,
                'client_pme':      self.client_pme,
                'client_large':    self.client_large,
            },
            'config_ia': {
                'criteres':    criteres_ia,
                'poids_total': sum(poids_list),
            } if criteres_ia else None,
            'meta': {
                'description': self.description or '',
                'creator_id':  self.create_uid.id if self.create_uid else None,
            },
        }

        self.sudo().write({'last_search_date': datetime.now()})

        try:
            response = requests.post(
                n8n_webhook_url,
                headers={'Content-Type': 'application/json'},
                json=payload,
                timeout=15,
            )
            _logger.info("Scrape envoyé : %s → HTTP %s | %s",
                         self.name, response.status_code, response.text[:300])

            if response.status_code >= 400:
                error_detail = response.text[:500] or "Aucun détail"
                if self.notify_odoo:
                    self.message_post(
                        body=markupsafe.Markup(
                            f"<b>Erreur N8N</b> (HTTP {response.status_code})<br/>"
                            f"<pre>{error_detail}</pre>"
                        ),
                        message_type='notification', subtype_xmlid='mail.mt_note',
                    )
                return

            if not response.text or not response.text.strip():
                if self.notify_odoo:
                    self.message_post(
                        body=markupsafe.Markup("<b>Réponse N8N vide</b> — Vérifiez votre workflow."),
                        message_type='notification', subtype_xmlid='mail.mt_note',
                    )
                return

            try:
                resp_json = response.json()
            except json.JSONDecodeError:
                if self.notify_odoo:
                    self.message_post(
                        body=markupsafe.Markup(
                            f"<b>Réponse N8N non-JSON</b><br/><pre>{response.text[:500]}</pre>"
                        ),
                        message_type='notification', subtype_xmlid='mail.mt_note',
                    )
                return

            if isinstance(resp_json, dict) and resp_json.get('error'):
                error_msg = resp_json.get('message', resp_json.get('error', 'Erreur inconnue'))
                if self.notify_odoo:
                    self.message_post(
                        body=markupsafe.Markup(f"<b>Erreur workflow N8N</b><br/>{error_msg}"),
                        message_type='notification', subtype_xmlid='mail.mt_note',
                    )
                return

            if resp_json.get('message') == 'Workflow was started':
                if self.notify_odoo:
                    self.message_post(
                        body=markupsafe.Markup(
                            f"<b>Scraping lancé en arrière-plan</b><br/>"
                            f"Mots-clés : <b>{mots_cles}</b><br/>"
                            f"Plateformes : <b>{', '.join(plateformes_actives)}</b><br/>"
                            f"<i>Les résultats seront disponibles une fois le traitement terminé.</i>"
                        ),
                        message_type='notification', subtype_xmlid='mail.mt_note',
                    )
                # 🔥 NE PAS ARRÊTER is_scraping ici — attendre la réponse de n8n
                return

            nb_offres   = resp_json.get('total_found',   resp_json.get('count',          None))
            nb_filtrees = resp_json.get('filtered_out',  resp_json.get('filtered_count', None))
            nb_leads    = resp_json.get('leads_created', resp_json.get('created_count',  None))

            if nb_offres is None and nb_leads is None:
                if self.notify_odoo:
                    self.message_post(
                        body=markupsafe.Markup(
                            f"<b>Réponse N8N incomplète</b><br/>"
                            f"<pre>{json.dumps(resp_json, indent=2)[:500]}</pre>"
                        ),
                        message_type='notification', subtype_xmlid='mail.mt_note',
                    )
                return

            if self.notify_odoo:
                self.message_post(
                    body=markupsafe.Markup(
                        f"<b>Scraping terminé</b><br/>"
                        f"Offres trouvées : <b>{nb_offres if nb_offres is not None else 'N/A'}</b><br/>"
                        f"Filtrées : <b>{nb_filtrees if nb_filtrees is not None else 'N/A'}</b><br/>"
                        f"Leads créés : <b>{nb_leads if nb_leads is not None else 'N/A'}</b>"
                    ),
                    message_type='notification', subtype_xmlid='mail.mt_note',
                )

            if nb_leads == 0 and self.notify_odoo:
                self.message_post(
                    body=markupsafe.Markup(
                        f"<b>Aucun lead créé</b> pour les mots-clés : {mots_cles}<br/>"
                        f"Vérifiez vos critères ou élargissez votre recherche."
                    ),
                    message_type='notification', subtype_xmlid='mail.mt_note',
                )

            if self.notify_email and self.notify_email_ids:
                emails = ','.join(self.notify_email_ids.mapped('email'))
                self.env['mail.mail'].sudo().create({
                    'subject': f'[Veille] {self.name} – terminée',
                    'body_html': (
                        f'<p>La veille <b>{self.name}</b> s\'est terminée.</p>'
                        f'<p>Mots-clés : {mots_cles}</p>'
                        f'<p>Plateformes : {", ".join(plateformes_actives)}</p>'
                        f'<p>Résultats : {nb_offres} offres, {nb_leads} leads créés</p>'
                    ),
                    'email_to': emails,
                }).send()

        except requests.exceptions.ConnectionError:
            if self.notify_odoo:
                self.message_post(
                    body=markupsafe.Markup(
                        f"<b>Impossible de contacter N8N</b><br/><code>{n8n_webhook_url}</code>"
                    ),
                    message_type='notification', subtype_xmlid='mail.mt_note',
                )
            raise ValidationError(f"Connexion N8N refusée — {n8n_webhook_url}")

        except requests.exceptions.Timeout:
            if self.notify_odoo:
                self.message_post(
                    body=markupsafe.Markup("<b>Timeout N8N</b> — Pas de réponse en 15s."),
                    message_type='notification', subtype_xmlid='mail.mt_note',
                )
            raise ValidationError("Timeout : N8N n'a pas répondu à temps (15s).")

        except requests.exceptions.RequestException as e:
            if self.notify_odoo:
                self.message_post(
                    body=markupsafe.Markup(f"<b>Erreur réseau</b> : {str(e)}"),
                    message_type='notification', subtype_xmlid='mail.mt_note',
                )
            raise ValidationError(f"Erreur réseau N8N : {str(e)}")

        except Exception as e:
            if self.notify_odoo:
                self.message_post(
                    body=markupsafe.Markup(f"<b>Erreur inattendue</b> : {str(e)}"),
                    message_type='notification', subtype_xmlid='mail.mt_note',
                )
            raise ValidationError(f"Erreur inattendue : {str(e)}")

        finally:
            # 🔥 ARRÊTER LE SCRAPING (même en cas d'erreur)
            self.sudo().write({'is_scraping': False, 'scrape_in_progress': False})

    # =========================================================================
    # CALLBACK N8N — MISE À JOUR APRÈS SCRAPING ASYNCHRONE
    # Appelée par le contrôleur /api/piste/scrape_done quand N8N termine
    # =========================================================================
    def _handle_scrape_done(self, results):
        """
        results = {
            'total_found':   int|None,
            'filtered_out':  int|None,
            'leads_created': int|None,
        }
        - Poste un message dans le chatter
        - Envoie un email si notify_email est activé
        - Remet is_scraping = False → le polling JS détecte et rafraîchit la vue
        """
        self.ensure_one()

        # Sécurité : s'assurer que results est bien un dict
        if not isinstance(results, dict):
            results = {}

        nb_offres   = results.get('total_found')
        nb_filtrees = results.get('filtered_out')
        nb_leads    = results.get('leads_created')
        mots_cles   = ', '.join(self.keywords_required_ids.mapped('name'))

        if self.notify_odoo:
            self.message_post(
                body=markupsafe.Markup(
                    "<b>Scraping terminé</b><br/>"
                    f"Offres trouvées : <b>{nb_offres if nb_offres is not None else 'N/A'}</b><br/>"
                    f"Filtrées : <b>{nb_filtrees if nb_filtrees is not None else 'N/A'}</b><br/>"
                    f"Leads créés : <b>{nb_leads if nb_leads is not None else 'N/A'}</b>"
                ),
                message_type='notification', subtype_xmlid='mail.mt_note',
            )

        if nb_leads == 0 and self.notify_odoo:
            self.message_post(
                body=markupsafe.Markup(
                    f"<b>Aucun lead créé</b> pour les mots-clés : {mots_cles}<br/>"
                    "Vérifiez vos critères ou élargissez votre recherche."
                ),
                message_type='notification', subtype_xmlid='mail.mt_note',
            )

        if self.notify_email and self.notify_email_ids:
            emails = ','.join(self.notify_email_ids.mapped('email'))
            self.env['mail.mail'].sudo().create({
                'subject': f'[Veille] {self.name} – terminée',
                'body_html': (
                    f'<p>La veille <b>{self.name}</b> s\'est terminée.</p>'
                    f'<p>Mots-clés : {mots_cles}</p>'
                    f'<p>Résultats : {nb_offres} offres, {nb_leads} leads créés</p>'
                ),
                'email_to': emails,
            }).send()

        # RESET is_scraping — le polling JS détectera ce changement et rechargera la vue
        self.sudo().write({'is_scraping': False, 'scrape_in_progress': False})

        _logger.info(
            "Scraping async terminé pour '%s' (ID %s) — %s offres, %s leads",
            self.name, self.id, nb_offres, nb_leads
        )

    # =========================================================================
    # ACTIONS SMART BUTTONS
    # =========================================================================
    def action_view_offers(self):
        """Smart button pour voir les offres trouvées"""
        return {
            'type': 'ir.actions.act_window',
            'name': f'Offres trouvées – {self.name}',
            'res_model': 'piste.offer',
            'view_mode': 'tree,form',
            'domain': [('source_id', '=', self.id)],
            'context': {'default_source_id': self.id},
        }

    def action_view_crm_leads(self):
        """Smart button pour voir les pistes (leads) créées"""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Pistes – {self.name}',
            'res_model': 'crm.lead',
            'view_mode': 'tree,form,kanban',
            'domain': [('piste_source_id', '=', self.id)],
            'context': {'default_piste_source_id': self.id, 'default_type': 'lead'},
        }

    def action_view_crm_opportunities(self):
        """Smart button pour voir les opportunités créées"""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Opportunités – {self.name}',
            'res_model': 'crm.lead',
            'view_mode': 'tree,form,kanban',
            'domain': [
                ('piste_source_id', '=', self.id),
                ('type', '=', 'opportunity'),
            ],
            'context': {
                'default_piste_source_id': self.id,
                'default_type': 'opportunity',
            },
        }

    # =========================================================================
    # MÉTHODES DE DISPLAY
    # =========================================================================
    def name_get(self):
        return [(rec.id, f"Veille – {rec.name}") for rec in self]