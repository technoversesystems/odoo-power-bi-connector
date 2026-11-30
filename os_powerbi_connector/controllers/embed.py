import json

from markupsafe import escape

from odoo import http
from odoo.http import request

PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"/><title>%(title)s</title>
<style>html,body{margin:0;height:100%%;font-family:sans-serif}#report{height:100%%}#error{padding:24px;color:#b00020}</style>
</head><body><div id="report"></div><div id="error"></div>
<script src="%(sdk)s"></script>
<script>
var config = %(config)s;
var models = window['powerbi-client'].models;
window.powerbi.embed(document.getElementById('report'), {
    type: config.type, id: config.id, embedUrl: config.embedUrl, accessToken: config.accessToken,
    tokenType: models.TokenType.Embed, filters: config.filters,
    settings: {panes: {filters: {visible: config.filterPane}}}
});
</script></body></html>"""


class PowerbiEmbed(http.Controller):
    """Full-page report view, used where the backend client action is not available (Odoo 14 and 15)."""

    @http.route('/powerbi/embed/<int:report_id>', type='http', auth='user')
    def embed(self, report_id, res_model=None, res_id=None, **kw):
        report = request.env['powerbi.report'].browse(report_id).exists()
        if not report:
            return request.not_found()
        config = report.get_embed_config(res_model, res_id)
        return request.make_response(PAGE % {
            'title': escape(config['name']),
            'sdk': escape(config['sdkUrl']),
            'config': json.dumps(config).replace('</', '<\\/'),
        })
