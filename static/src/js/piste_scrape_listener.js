/** @odoo-module **/
// =============================================================================
// Fichier : static/src/js/piste_scrape_listener.js
// Description : Polling qui détecte la fin du scraping et rafraîchit la vue.
// Version avec logs de debug (console.log) pour diagnostic.
// =============================================================================

import { registry } from "@web/core/registry";
import { formView } from "@web/views/form/form_view";
import { FormController } from "@web/views/form/form_controller";
import { useService } from "@web/core/utils/hooks";
import { onMounted, onWillUnmount } from "@odoo/owl";

const POLL_INTERVAL_MS = 3000;
const LOG_PREFIX = "[PisteScrape]";

export class PisteSourceFormController extends FormController {
    setup() {
        super.setup();
        this.orm = useService("orm");
        this.notification = useService("notification");
        this._pollInterval = null;
        this._lastIsScraping = null;
        this._lastLeadCount = null;

        onMounted(() => {
            console.log(`${LOG_PREFIX} Controller monté — resId=${this.props.resId}, model=${this.props.resModel}`);
            this._startPolling();
        });

        onWillUnmount(() => {
            console.log(`${LOG_PREFIX} Controller démonté — polling arrêté`);
            this._stopPolling();
        });
    }

    _startPolling() {
        if (this._pollInterval) {
            return;
        }
        console.log(`${LOG_PREFIX} Démarrage polling (interval ${POLL_INTERVAL_MS}ms)`);
        // Premier check immédiat pour capturer l'état initial
        this._checkScrapingStatus();
        this._pollInterval = setInterval(() => {
            this._checkScrapingStatus();
        }, POLL_INTERVAL_MS);
    }

    _stopPolling() {
        if (this._pollInterval) {
            clearInterval(this._pollInterval);
            this._pollInterval = null;
        }
    }

    async _checkScrapingStatus() {
        const resId = this.props.resId;
        if (!resId || this.props.resModel !== "piste.source") {
            return;
        }

        try {
            const records = await this.orm.read(
                "piste.source",
                [resId],
                ["is_scraping", "crm_lead_count"]
            );
            if (!records || records.length === 0) {
                return;
            }
            const record = records[0];
            const isScrapingNow = Boolean(record.is_scraping);
            const leadCountNow = Number(record.crm_lead_count || 0);

            console.log(
                `${LOG_PREFIX} Poll : is_scraping=${isScrapingNow}, leads=${leadCountNow} ` +
                `(précédent : scraping=${this._lastIsScraping}, leads=${this._lastLeadCount})`
            );

            // Détection transition : scraping terminé
            const scrapingJustEnded = this._lastIsScraping === true && isScrapingNow === false;
            // Détection : nouveau lead apparu
            const newLeadsDetected = this._lastLeadCount !== null && leadCountNow > this._lastLeadCount;

            if (scrapingJustEnded || newLeadsDetected) {
                console.log(`${LOG_PREFIX} 🎉 Transition détectée ! Refresh de la vue...`);
                this.notification.add(
                    `Scraping terminé — ${leadCountNow} piste(s) au total.`,
                    {
                        type: "success",
                        title: "Veille terminée",
                        sticky: false,
                    }
                );
                // Rafraîchit la vue
                await this._refreshView();
            }

            this._lastIsScraping = isScrapingNow;
            this._lastLeadCount = leadCountNow;
        } catch (error) {
            console.warn(`${LOG_PREFIX} Erreur polling :`, error);
        }
    }

    async _refreshView() {
        try {
            if (this.model && this.model.root && typeof this.model.root.load === "function") {
                await this.model.root.load();
                console.log(`${LOG_PREFIX} ✅ Vue rechargée via model.root.load()`);
                return;
            }
            console.warn(`${LOG_PREFIX} model.root.load() indisponible, essai via action.doAction`);
        } catch (error) {
            console.warn(`${LOG_PREFIX} Erreur refresh :`, error);
        }
    }
}

export const pisteSourceFormView = {
    ...formView,
    Controller: PisteSourceFormController,
};

registry.category("views").add("piste_source_form", pisteSourceFormView);