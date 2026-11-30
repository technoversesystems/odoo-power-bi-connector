from datetime import timedelta

from odoo import api, fields, models


class PowerbiLog(models.Model):
    _name = 'powerbi.log'
    _description = 'Power BI Sync Log'
    _order = 'id desc'

    connection_id = fields.Many2one('powerbi.connection', ondelete='cascade', index=True)
    operation = fields.Char(required=True)
    status = fields.Selection([('ok', 'Success'), ('error', 'Failed')], required=True, index=True)
    rows = fields.Integer(help='Rows sent, for data pushes.')
    duration = fields.Float(string='Seconds', digits=(16, 2))
    attempts = fields.Integer(default=1)
    message = fields.Text()

    @api.autovacuum
    def _gc_old_logs(self):
        """Keep 60 days of logs."""
        self.search([('create_date', '<', fields.Datetime.now() - timedelta(days=60))]).unlink()
