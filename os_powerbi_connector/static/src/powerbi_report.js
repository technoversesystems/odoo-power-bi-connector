/** @odoo-module */

import { Component, onMounted, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { loadJS } from "@web/core/assets";

/**
 * Shows a Power BI report or dashboard inside Odoo with Microsoft's powerbi-client SDK.
 * The embed token comes from powerbi.report.get_embed_config() and is renewed before it expires.
 */
export class PowerbiReportAction extends Component {
    static template = "os_powerbi_connector.PowerbiReport";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.container = useRef("container");
        this.state = useState({ error: false, loading: true });
        const params = this.props.action.params || {};
        this.args = [[params.report_id], params.res_model || false, params.res_id || false];
        onMounted(() => this.embed());
        onWillUnmount(() => {
            clearTimeout(this.timer);
            if (window.powerbi && this.container.el) {
                window.powerbi.reset(this.container.el);
            }
        });
    }

    async embed() {
        try {
            const config = await this.orm.call("powerbi.report", "get_embed_config", this.args);
            await loadJS(config.sdkUrl);
            const models = window["powerbi-client"].models;
            this.embedded = window.powerbi.embed(this.container.el, {
                type: config.type,
                id: config.id,
                embedUrl: config.embedUrl,
                accessToken: config.accessToken,
                tokenType: models.TokenType.Embed,
                filters: config.filters,
                settings: { panes: { filters: { visible: config.filterPane } }, background: models.BackgroundType.Transparent },
            });
            this.scheduleRefresh(config.expiration);
        } catch (e) {
            this.state.error = e.data?.message || e.message || String(e);
        }
        this.state.loading = false;
    }

    scheduleRefresh(expiration) {
        if (!expiration) {
            return;
        }
        const wait = Math.max(new Date(expiration).getTime() - Date.now() - 5 * 60 * 1000, 60 * 1000);
        this.timer = setTimeout(async () => {
            const config = await this.orm.call("powerbi.report", "get_embed_config", this.args);
            await this.embedded.setAccessToken(config.accessToken);
            this.scheduleRefresh(config.expiration);
        }, wait);
    }
}

registry.category("actions").add("powerbi_report", PowerbiReportAction);
