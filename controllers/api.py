# -*- coding: utf-8 -*-
# =============================================================================
# Module : crm_menu_override
# Fichier : controllers/api.py
# Description : API REST pour la création de leads CRM depuis N8N
#               avec création d'offres piste.offer et attachement PDF.
#               + Callback de fin de scraping avec notification bus Odoo.
#               + Endpoint de reporting de tokens LLM consommés par N8N.
# =============================================================================

from odoo import http  # type: ignore
from odoo.http import request  # type: ignore
import json
import base64
import logging

_logger = logging.getLogger(__name__)


class CRMAPI(http.Controller):

    # =========================================================================
    # AUTHENTIFICATION VIA API KEY ODOO 17
    # =========================================================================
    def _authenticate_api_key(self):
        """
        Vérifie la clé API dans le header Authorization (Bearer token).
        Utilise le système natif res.users.apikeys d'Odoo 17.
        Retourne (uid, None) si valide, (None, response_erreur) sinon.
        """
        auth_header = request.httprequest.headers.get('Authorization')

        if not auth_header or not auth_header.startswith('Bearer '):
            return None, request.make_response(
                json.dumps({'success': False, 'error': 'Clé API manquante'}),
                headers={'Content-Type': 'application/json'},
                status=401
            )

        key = auth_header.split(' ')[1]

        try:
            uid = request.env['res.users.apikeys']._check_credentials(
                scope='rpc',
                key=key
            )
        except Exception:
            uid = None

        if not uid:
            return None, request.make_response(
                json.dumps({'success': False, 'error': 'Clé API invalide'}),
                headers={'Content-Type': 'application/json'},
                status=401
            )

        return uid, None

    # =========================================================================
    # POST /api/crm/lead/bulk_create
    # Crée des offres piste.offer + leads CRM depuis N8N et attache le PDF
    # =========================================================================
    @http.route(
        '/api/crm/lead/bulk_create',
        type='http',
        auth='none',
        methods=['POST'],
        csrf=False,
        save_session=False
    )
    def bulk_create_leads(self, **kw):
        """
        Reçoit une liste d'offres depuis N8N.
        CRÉE :
        1. Une offre dans piste.offer (visible dans "Pistes trouvées")
        2. Un lead dans crm.lead (avec lien vers l'offre)
        Attache automatiquement le PDF si pdf_base64 est fourni.
        """
        uid, error_response = self._authenticate_api_key()
        if error_response:
            return error_response

        env = request.env(user=uid)

        try:
            data = json.loads(request.httprequest.data or '{}')
            offers_list = data.get('offers', [])

            if not offers_list:
                return request.make_response(
                    json.dumps({'success': False, 'error': 'Aucune offre fournie'}),
                    headers={'Content-Type': 'application/json'},
                    status=400
                )

            created_leads = []

            for item in offers_list:
                if not item.get('name'):
                    _logger.warning("Offre ignorée : name manquant")
                    continue

                try:
                    # ══════════════════════════════════════════════════════
                    # 1. CRÉER L'OFFRE DANS piste.offer
                    # ══════════════════════════════════════════════════════
                    piste_source_id = item.get('piste_source_id') or item.get('source_id')

                    if piste_source_id:
                        try:
                            source_id_int = int(piste_source_id)
                            source_exists = env['piste.source'].sudo().browse(source_id_int).exists()
                            if not source_exists:
                                _logger.warning("⚠️ source_id=%s introuvable", piste_source_id)
                                piste_source_id = None
                            else:
                                piste_source_id = source_id_int
                        except (ValueError, TypeError):
                            _logger.warning("⚠️ source_id=%s invalide", piste_source_id)
                            piste_source_id = None

                    offer_vals = {
                        'name': item.get('name'),
                        'source_id': piste_source_id,
                        'url': item.get('url'),
                        'description': item.get('description'),
                        'website': item.get('website') or item.get('platform'),
                        'budget': item.get('budget'),
                        'publication_date': item.get('publication_date'),
                        'status': 'new',
                        'notes': item.get('notes') or '',
                    }

                    # ─────────────────────────────────────────────────────────
                    # 1.bis  DÉDUPLICATION — vérifier si l'offre existe déjà
                    # ─────────────────────────────────────────────────────────
                    _logger.info("🔍 Recherche doublon pour name=%s, source_id=%s",
                                 item.get('name'), piste_source_id)
                    try:
                        if piste_source_id:
                            existing_offer = env['piste.offer'].sudo().search([
                                ('name', '=', item.get('name')),
                                ('source_id', '=', piste_source_id)
                            ], limit=1)
                        else:
                            existing_offer = env['piste.offer'].sudo().search([
                                ('name', '=', item.get('name'))
                            ], limit=1)
                        _logger.info("🔍 Doublon trouvé ? %s", bool(existing_offer))
                    except Exception as dedup_search_error:
                        _logger.exception("❌ Erreur recherche doublon: %s", dedup_search_error)
                        existing_offer = False

                    # CAS 1 : Offre existe ET a déjà un lead → ON SKIP
                    try:
                        has_lead = bool(existing_offer and existing_offer.lead_id)
                    except Exception as e:
                        _logger.warning("⚠️  Lecture lead_id impossible: %s", e)
                        has_lead = False

                    if existing_offer and has_lead:
                        _logger.info(
                            "⏭️  SKIP : offre déjà traitée — offer_id=%s, lead_id=%s, name=%s",
                            existing_offer.id, existing_offer.lead_id.id, item.get('name')
                        )
                        created_leads.append({
                            'lead_id':         existing_offer.lead_id.id,
                            'offer_id':        existing_offer.id,
                            'name':            existing_offer.name,
                            'piste_source_id': piste_source_id,
                            'pdf_attached':    False,
                            'skipped':         True,
                            'reason':          'already_exists',
                        })
                        continue  # passe à l'offre suivante

                    # CAS 2 : Offre existe mais SANS lead → on réutilise
                    if existing_offer:
                        offer = existing_offer
                        _logger.info("✓ Offre existante (sans lead) : ID %s", offer.id)
                    # CAS 3 : Offre n'existe pas → on la crée
                    else:
                        try:
                            offer = env['piste.offer'].sudo().create(offer_vals)
                            _logger.info("✅ Offre créée : ID %s - %s", offer.id, offer.name)
                        except Exception as create_err:
                            _logger.exception("❌ Erreur création offer: %s", create_err)
                            raise

                    # ══════════════════════════════════════════════════════
                    # 2. CRÉER LE CONTACT SI FOURNI
                    # ══════════════════════════════════════════════════════
                    contact_partner = None
                    if item.get('contact_name') or item.get('email_from'):
                        contact_vals = {
                            'name': item.get('contact_name', 'Contact'),
                            'email': item.get('email_from'),
                            'phone': item.get('phone'),
                            'mobile': item.get('mobile'),
                            'function': item.get('function'),
                            'is_company': False,
                            'type': 'contact',
                        }
                        contact_partner = env['res.partner'].sudo().create(contact_vals)
                        _logger.info("✅ Contact créé : ID %s", contact_partner.id)

                    # ══════════════════════════════════════════════════════
                    # 3. CRÉER LE LEAD CRM
                    # ══════════════════════════════════════════════════════
                    lead_vals = {
                        'name': item.get('name'),
                        'type': 'lead',
                        'contact_name': item.get('contact_name'),
                        'email_from': item.get('email_from'),
                        'phone': item.get('phone'),
                        'mobile': item.get('mobile'),
                        'website': item.get('website'),
                        'function': item.get('function'),
                        'email_cc': item.get('email_cc'),
                        'street': item.get('street'),
                        'street2': item.get('street2'),
                        'city': item.get('city'),
                        'zip': item.get('zip'),
                        'user_id': item.get('user_id'),
                        'team_id': item.get('team_id'),
                        'partner_name': item.get('company_name'),
                        'partner_id': item.get('partner_id'),
                        'contact_partner_id': contact_partner.id if contact_partner else item.get('contact_partner_id'),
                        'country_id': item.get('country_id'),
                        'state_id': item.get('state_id'),
                        'business_unit_id': item.get('business_unit_id'),
                        'offre_id': item.get('offre_id'),
                        'sub_offre_id': item.get('sub_offre_id'),
                        'probability': int(item.get('probability', 0)) if item.get('probability') else 0,
                        'expected_revenue': float(item.get('expected_revenue', 0)) if item.get('expected_revenue') else 0,
                        'date_deadline': item.get('date_deadline'),
                        'description': item.get('description'),
                        'Mode_de_livraison': item.get('Mode_de_livraison'),
                        'piste_source_id': piste_source_id,
                    }

                    lead = env['crm.lead'].sudo().create(lead_vals)
                    _logger.info("✅ Lead créé : ID %s", lead.id)

                    # ══════════════════════════════════════════════════════
                    # 4. LIER L'OFFRE AU LEAD
                    # ══════════════════════════════════════════════════════
                    if offer and lead:
                        try:
                            lead.flush_recordset()
                            offer.sudo().write({'lead_id': lead.id})
                            offer.flush_recordset()

                            env.cr.execute(
                                "SELECT lead_id FROM piste_offer WHERE id = %s",
                                (offer.id,)
                            )
                            result = env.cr.fetchone()
                            db_lead_id = result[0] if result else None

                            if db_lead_id != lead.id:
                                env.cr.execute(
                                    "UPDATE piste_offer SET lead_id = %s WHERE id = %s",
                                    (lead.id, offer.id)
                                )
                                _logger.info("✅ Liaison forcée SQL: offre=%s, lead=%s",
                                             offer.id, lead.id)
                        except Exception as link_error:
                            _logger.error("❌ Erreur liaison: %s", str(link_error))
                            try:
                                env.cr.execute(
                                    "UPDATE piste_offer SET lead_id = %s WHERE id = %s",
                                    (lead.id, offer.id)
                                )
                            except Exception as sql_error:
                                _logger.error("❌ Échec total liaison: %s", str(sql_error))

                    # ══════════════════════════════════════════════════════
                    # 5. PERTINENCE
                    # ══════════════════════════════════════════════════════
                    pertinence = item.get('pertinence')
                    if pertinence:
                        mapping = [
                            ('Savoir-faire / Adéquation métier', 'savoir_faire_resultat', 'savoir_faire_note'),
                            ('Potentiel client / Récurrence', 'potentiel_client_resultat', 'potentiel_client_note'),
                            ("Chiffre d'affaires", 'chiffre_affaires_resultat', 'chiffre_affaires_note'),
                            ('Durée & récurrence du projet', 'duree_recurence_resultat', 'duree_recurence_note'),
                            ('Délai de réponse', 'delai_reponse_resultat', 'delai_reponse_note'),
                        ]
                        for critere_name, res_key, note_key in mapping:
                            line = env['crm.lead.pertinence.line'].sudo().search([
                                ('lead_id', '=', lead.id),
                                ('critere', '=', critere_name),
                            ], limit=1)
                            if line:
                                line.write({
                                    'resultat': pertinence.get(res_key, ''),
                                    'note': float(pertinence.get(note_key, 0) or 0),
                                })

                    # ══════════════════════════════════════════════════════
                    # 6. ATTACHER LE PDF
                    # ══════════════════════════════════════════════════════
                    pdf_base64 = item.get('pdf_base64')
                    pdf_filename = item.get('pdf_filename', 'document.pdf')
                    pdf_attached = False
                    if pdf_base64 and pdf_base64 not in ('filesystem-v2', '', None):
                        try:
                            env['ir.attachment'].sudo().create({
                                'name': pdf_filename,
                                'type': 'binary',
                                'datas': pdf_base64,
                                'res_model': 'crm.lead',
                                'res_id': lead.id,
                                'mimetype': 'application/pdf',
                            })
                            pdf_attached = True
                            _logger.info("✅ PDF '%s' attaché au lead ID %s", pdf_filename, lead.id)
                        except Exception as pdf_error:
                            _logger.warning("⚠️ PDF non attaché : %s", str(pdf_error))

                    created_leads.append({
                        'lead_id': lead.id,
                        'offer_id': offer.id,
                        'name': lead.name,
                        'contact_name': lead.contact_name,
                        'contact_id': contact_partner.id if contact_partner else None,
                        'Mode_de_livraison': lead.Mode_de_livraison,
                        'business_unit_id': lead.business_unit_id.id if lead.business_unit_id else None,
                        'business_unit_name': lead.business_unit_id.name if lead.business_unit_id else None,
                        'offre_id': lead.offre_id.id if lead.offre_id else None,
                        'offre_name': lead.offre_id.name if lead.offre_id else None,
                        'sub_offre_id': lead.sub_offre_id.id if lead.sub_offre_id else None,
                        'sub_offre_name': lead.sub_offre_id.name if lead.sub_offre_id else None,
                        'piste_source_id': piste_source_id,
                        'pdf_attached': pdf_attached,
                    })

                except Exception as lead_error:
                    _logger.exception("❌ Erreur création lead/offre : %s", lead_error)
                    continue

            return request.make_response(
                json.dumps({
                    'success': True,
                    'created_count': len(created_leads),
                    'leads': created_leads,
                    'message': f'{len(created_leads)} lead(s) et offre(s) créé(s) avec succès'
                }),
                headers={'Content-Type': 'application/json'},
                status=201
            )

        except Exception as e:
            _logger.exception("❌ Erreur bulk_create_leads")
            return request.make_response(
                json.dumps({'success': False, 'error': str(e)}),
                headers={'Content-Type': 'application/json'},
                status=500
            )

    # =========================================================================
    # POST /api/crm/lead/attach_pdf
    # Attache un PDF en multipart/form-data à un lead existant
    # =========================================================================
    @http.route(
        '/api/crm/lead/attach_pdf',
        type='http',
        auth='none',
        methods=['POST'],
        csrf=False,
        save_session=False
    )
    def attach_pdf(self, **kw):
        uid, error_response = self._authenticate_api_key()
        if error_response:
            return error_response

        env = request.env(user=uid)

        try:
            lead_id = kw.get('lead_id')
            filename = kw.get('filename', 'document.pdf')
            pdf_file = request.httprequest.files.get('pdf_file')

            if not lead_id or not pdf_file:
                return request.make_response(
                    json.dumps({'success': False, 'error': 'lead_id et pdf_file sont obligatoires'}),
                    headers={'Content-Type': 'application/json'},
                    status=400
                )

            lead = env['crm.lead'].sudo().browse(int(lead_id))
            if not lead.exists():
                return request.make_response(
                    json.dumps({'success': False, 'error': f'Lead {lead_id} introuvable'}),
                    headers={'Content-Type': 'application/json'},
                    status=404
                )

            pdf_data = base64.b64encode(pdf_file.read()).decode('utf-8')

            attachment = env['ir.attachment'].sudo().create({
                'name': filename,
                'type': 'binary',
                'datas': pdf_data,
                'res_model': 'crm.lead',
                'res_id': lead.id,
                'mimetype': 'application/pdf',
            })

            _logger.info("PDF '%s' attaché au lead ID %s", filename, lead.id)
            return request.make_response(
                json.dumps({
                    'success': True,
                    'attachment_id': attachment.id,
                    'lead_id': lead.id,
                    'filename': filename,
                }),
                headers={'Content-Type': 'application/json'},
                status=201
            )

        except Exception as e:
            _logger.exception("Erreur attach_pdf")
            return request.make_response(
                json.dumps({'success': False, 'error': str(e)}),
                headers={'Content-Type': 'application/json'},
                status=500
            )

    # =========================================================================
    # GET /api/crm/lead
    # Retourne la liste de tous les leads CRM
    # =========================================================================
    @http.route(
        '/api/crm/lead',
        type='http',
        auth='none',
        methods=['GET'],
        csrf=False,
        save_session=False
    )
    def get_leads(self, **kw):
        uid, error_response = self._authenticate_api_key()
        if error_response:
            return error_response

        env = request.env(user=uid)

        try:
            leads = env['crm.lead'].sudo().search([])

            leads_data = []
            for lead in leads:
                leads_data.append({
                    'id': lead.id,
                    'name': lead.name,
                    'email_from': lead.email_from,
                    'phone': lead.phone,
                    'contact_name': lead.contact_name,
                    'contact_id': lead.contact_partner_id.id if lead.contact_partner_id else None,
                    'website': lead.website,
                    'partner_id': lead.partner_id.id if lead.partner_id else None,
                    'probability': lead.probability,
                    'expected_revenue': lead.expected_revenue,
                    'user_id': lead.user_id.id if lead.user_id else None,
                    'Mode_de_livraison': lead.Mode_de_livraison,
                    'business_unit_id': lead.business_unit_id.id if lead.business_unit_id else None,
                    'business_unit_name': lead.business_unit_id.name if lead.business_unit_id else None,
                    'offre_id': lead.offre_id.id if lead.offre_id else None,
                    'offre_name': lead.offre_id.name if lead.offre_id else None,
                    'sub_offre_id': lead.sub_offre_id.id if lead.sub_offre_id else None,
                    'sub_offre_name': lead.sub_offre_id.name if lead.sub_offre_id else None,
                    'piste_source_id': lead.piste_source_id.id if lead.piste_source_id else None,
                    'create_date': lead.create_date.isoformat() if lead.create_date else None,
                })

            return request.make_response(
                json.dumps({
                    'success': True,
                    'count': len(leads_data),
                    'leads': leads_data
                }),
                headers={'Content-Type': 'application/json'},
                status=200
            )

        except Exception as e:
            _logger.exception("Erreur get_leads")
            return request.make_response(
                json.dumps({'success': False, 'error': str(e)}),
                headers={'Content-Type': 'application/json'},
                status=500
            )

    # =========================================================================
    # POST /api/piste/scrape_done
    # Callback N8N — signale la fin du scraping.
    # Le polling JS côté client détecte is_scraping=False et rafraîchit la vue.
    # =========================================================================
    @http.route(
        '/api/piste/scrape_done',
        type='http',
        auth='none',
        methods=['POST'],
        csrf=False,
        save_session=False
    )
    def scrape_done(self, **kw):
        """
        Reçoit le callback de fin de scraping depuis N8N.

        JSON attendu :
        {
            "source_id": 42,
            "total_found": 25,
            "filtered_out": 10,
            "leads_created": 15
        }
        """
        uid, error_response = self._authenticate_api_key()
        if error_response:
            return error_response

        env = request.env(user=uid)

        try:
            # Parse robuste : gère le cas où le body est double-encodé
            raw = request.httprequest.data or b'{}'
            if isinstance(raw, bytes):
                raw = raw.decode('utf-8', errors='replace')

            _logger.info("scrape_done raw body reçu : %s", raw[:500])

            data = json.loads(raw)
            # Si data est encore une string (double encodage), re-parser
            if isinstance(data, str):
                _logger.warning("scrape_done : body double-encodé détecté, re-parsing")
                data = json.loads(data)

            # Dernier filet de sécurité
            if not isinstance(data, dict):
                return request.make_response(
                    json.dumps({
                        'success': False,
                        'error': f'Body invalide — attendu objet JSON, reçu {type(data).__name__}'
                    }),
                    headers={'Content-Type': 'application/json'},
                    status=400
                )

            source_id = data.get('source_id')

            if not source_id:
                return request.make_response(
                    json.dumps({'success': False, 'error': 'source_id manquant'}),
                    headers={'Content-Type': 'application/json'},
                    status=400
                )

            source = env['piste.source'].sudo().browse(int(source_id))
            if not source.exists():
                return request.make_response(
                    json.dumps({'success': False, 'error': f'Source {source_id} introuvable'}),
                    headers={'Content-Type': 'application/json'},
                    status=404
                )

            # Mise à jour du modèle : is_scraping=False + message chatter
            results = {
                'total_found':   data.get('total_found'),
                'filtered_out':  data.get('filtered_out'),
                'leads_created': data.get('leads_created'),
            }
            source._handle_scrape_done(results)

            _logger.info(
                "✅ scrape_done OK pour source ID %s — offres=%s, leads=%s",
                source.id, results['total_found'], results['leads_created']
            )

            return request.make_response(
                json.dumps({
                    'success': True,
                    'source_id': source.id,
                    'message': 'Callback traité avec succès',
                }),
                headers={'Content-Type': 'application/json'},
                status=200
            )

        except json.JSONDecodeError as e:
            _logger.exception("❌ scrape_done : JSON invalide")
            return request.make_response(
                json.dumps({'success': False, 'error': f'JSON invalide : {str(e)}'}),
                headers={'Content-Type': 'application/json'},
                status=400
            )

        except Exception as e:
            _logger.exception("❌ Erreur scrape_done")
            return request.make_response(
                json.dumps({'success': False, 'error': str(e)}),
                headers={'Content-Type': 'application/json'},
                status=500
            )

   # ============================================================================
# PATCH À COLLER dans controllers/api.py
# À la fin de la classe CRMAPI (juste avant la dernière accolade fermante).
#
# ✅ Adapté à TON modèle piste.token.usage :
#    - source_id (Many2one piste.source)
#    - execution_id, workflow_name, node_name, model, provider
#    - prompt_tokens, completion_tokens
# ============================================================================

    @http.route(
        '/api/crm/lead/add_tokens',
        type='http',
        auth='none',
        methods=['POST'],
        csrf=False,
        save_session=False
    )
    def add_tokens(self, **kw):
        """
        Endpoint appelé par n8n APRÈS la fin du workflow principal.
        
        Body attendu :
        {
            "execution_id": "20546",
            "source_id": 213,                    # ID piste.source de la veille
            "token_usage_list": [
                {
                    "node_label": "OpenAI Chat Model",   # → mappé sur node_name
                    "model_name": "gpt-4.1-mini",         # → mappé sur model
                    "provider": "openai",
                    "prompt_tokens": 4364,
                    "completion_tokens": 193,
                    "workflow_name": "Boamp"
                },
                ...
            ]
        }
        """
        # 1. Auth
        uid, error_response = self._authenticate_api_key()
        if error_response:
            return error_response

        # 2. Body
        try:
            raw = request.httprequest.get_data(as_text=True) or '{}'
            data = json.loads(raw)
        except Exception as e:
            return request.make_response(
                json.dumps({'success': False, 'error': f'JSON invalide: {e}'}),
                headers={'Content-Type': 'application/json'},
                status=400
            )

        # 3. Validation
        execution_id = str(data.get('execution_id') or '')
        source_id    = data.get('source_id')
        token_list   = data.get('token_usage_list') or []

        if not source_id:
            return request.make_response(
                json.dumps({'success': False, 'error': 'source_id manquant'}),
                headers={'Content-Type': 'application/json'},
                status=400
            )

        try:
            source_id = int(source_id)
        except (TypeError, ValueError):
            return request.make_response(
                json.dumps({'success': False, 'error': 'source_id doit être un entier'}),
                headers={'Content-Type': 'application/json'},
                status=400
            )

        if not isinstance(token_list, list) or len(token_list) == 0:
            return request.make_response(
                json.dumps({'success': False, 'error': 'token_usage_list manquant ou vide'}),
                headers={'Content-Type': 'application/json'},
                status=400
            )

        env = request.env(user=uid)

        # 4. Vérifier que la veille existe
        source = env['piste.source'].sudo().browse(source_id)
        if not source.exists():
            return request.make_response(
                json.dumps({'success': False, 'error': f'piste.source #{source_id} introuvable'}),
                headers={'Content-Type': 'application/json'},
                status=404
            )

        # 5. Détection du provider (openai/google/other) selon le model_name
        def detect_provider(model_name):
            if not model_name:
                return 'other'
            m = model_name.lower()
            if m.startswith(('gpt-', 'o1', 'o3', 'text-')):
                return 'openai'
            if m.startswith('gemini'):
                return 'google'
            return 'other'

        # 6. Création des lignes
        created_count = 0
        errors = []

        for tk in token_list:
            if not isinstance(tk, dict):
                continue
            try:
                prompt_t     = int(tk.get('prompt_tokens')     or 0)
                completion_t = int(tk.get('completion_tokens') or 0)
                if prompt_t == 0 and completion_t == 0:
                    continue

                model_name = (tk.get('model_name') or tk.get('model') or 'unknown').strip()
                
                # Provider : si fourni utilise, sinon détecte
                provider = (tk.get('provider') or '').strip().lower()
                if provider not in ('openai', 'google', 'other'):
                    provider = detect_provider(model_name)

                env['piste.token.usage'].sudo().create({
                    'source_id':         source.id,
                    'execution_id':      execution_id or False,
                    'workflow_name':     (tk.get('workflow_name') or '').strip() or False,
                    'node_name':         (tk.get('node_label') or tk.get('node_name') or '').strip() or False,
                    'model':             model_name,
                    'provider':          provider,
                    'prompt_tokens':     prompt_t,
                    'completion_tokens': completion_t,
                })
                created_count += 1
            except Exception as e:
                err_msg = f"node {tk.get('node_label', '?')} : {str(e)}"
                _logger.warning("add_tokens: %s", err_msg)
                errors.append(err_msg)

        _logger.info(
            "📊 add_tokens: %s ligne(s) créée(s) pour veille %s exec %s",
            created_count, source_id, execution_id
        )

        return request.make_response(
            json.dumps({
                'success':       True,
                'created_count': created_count,
                'source_id':     source_id,
                'execution_id':  execution_id,
                'errors':        errors,
            }),
            headers={'Content-Type': 'application/json'},
            status=200
        )