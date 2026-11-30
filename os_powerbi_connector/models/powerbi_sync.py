import logging
import secrets
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, tools

_logger = logging.getLogger(__name__)


class PowerbiDataset(models.Model):
    _inherit = 'powerbi.dataset'

    auto_sync = fields.Boolean(string='Scheduled Sync', tracking=True)
    interval_number = fields.Integer(default=1)
    interval_type = fields.Selection([('minutes', 'Minutes'), ('hours', 'Hours'), ('days', 'Days')], default='hours')
    next_sync = fields.Datetime(copy=False)
    feed_enabled = fields.Boolean(string='OData Feed', help='Read-only feed for Power BI Desktop, Excel and other BI tools.')
    feed_token = fields.Char(copy=False, groups='base.group_system')
    feed_user_id = fields.Many2one('res.users', string='Feed Runs As', default=lambda self: self.env.user,
                                   help='The feed only shows records this user is allowed to read.')
    feed_url = fields.Char(compute='_compute_feed_url')

    @api.depends('feed_enabled')
    def _compute_feed_url(self):
        base = self.env['ir.config_parameter'].sudo().get_str('web.base.url')
        for rec in self:
            token = rec.sudo().feed_token
            rec.feed_url = '%s/powerbi/odata/%s/' % (base, token) if rec.feed_enabled and token else False

    def action_new_feed_token(self):
        for rec in self:
            rec.sudo().write({'feed_token': secrets.token_urlsafe(32), 'feed_enabled': True})
        return True

    def write(self, vals):
        res = super().write(vals)
        if vals.get('feed_enabled'):
            self.filtered(lambda r: not r.sudo().feed_token).action_new_feed_token()
        if 'auto_sync' in vals or 'interval_number' in vals or 'interval_type' in vals:
            for rec in self.filtered('auto_sync'):
                rec.next_sync = fields.Datetime.now()
        return res

    def _schedule_next(self):
        for rec in self:
            step = {rec.interval_type: max(rec.interval_number, 1)}  # e.g. {'hours': 2}
            rec.next_sync = fields.Datetime.now() + relativedelta(**step)

    @api.model
    def _cron_sync(self):
        """Sync every published dataset whose schedule is due; one failure does not stop the others."""
        due = self.search([('auto_sync', '=', True), ('pbi_id', '!=', False),
                           '|', ('next_sync', '=', False), ('next_sync', '<=', fields.Datetime.now())])
        for ds in due:
            ds._schedule_next()
            try:
                with self.env.cr.savepoint():
                    ds.action_sync()
            except Exception as e:  # noqa: BLE001 — logged, the cron goes on with the next dataset
                _logger.warning('Power BI scheduled sync of %s failed: %s', ds.name, e)
                ds.connection_id._log('Scheduled sync %s' % ds.name, False, message=str(e))
                ds.connection_id.message_post(body='Scheduled sync of dataset "%s" failed: %s' % (ds.name, e),
                                              subtype_xmlid='mail.mt_comment')
            if not tools.config['test_enable']:
                self.env.cr.commit()


class PowerbiTable(models.Model):
    _inherit = 'powerbi.table'

    realtime = fields.Boolean(string='Real-time', help='Send changes within a minute instead of waiting for the schedule.')

    @api.model
    @api.ormcache()
    def _realtime_models(self):
        tables = self.sudo().search([('realtime', '=', True), ('dataset_id.pbi_id', '!=', False)])
        return frozenset(tables.mapped('model_name'))

    @api.model_create_multi
    def create(self, vals_list):
        self.env.transaction.invalidate_ormcache('stable')
        return super().create(vals_list)

    def write(self, vals):
        if {'realtime', 'model_id', 'active'} & set(vals):
            self.env.transaction.invalidate_ormcache('stable')
        return super().write(vals)

    def unlink(self):
        self.env.transaction.invalidate_ormcache('stable')
        return super().unlink()


class PowerbiQueue(models.Model):
    _name = 'powerbi.queue'
    _description = 'Power BI Real-time Queue'
    _log_access = False

    model = fields.Char(required=True, index=True)
    res_id = fields.Integer(required=True)
    operation = fields.Selection([('create', 'Created'), ('write', 'Changed'), ('unlink', 'Deleted')], required=True)

    @api.model
    def _enqueue(self, model, ids, operation):
        self.sudo().create([{'model': model, 'res_id': i, 'operation': operation} for i in ids])

    @api.model
    def _cron_process(self):
        """Append new records; refresh a table fully when existing records changed or were deleted."""
        items = self.sudo().search([])
        if not items:
            return
        by_model = {}
        for it in items:
            by_model.setdefault(it.model, set()).add(it.operation)
        items.unlink()
        tables = self.env['powerbi.table'].sudo().search([('realtime', '=', True), ('dataset_id.pbi_id', '!=', False),
                                                         ('model_name', 'in', list(by_model))])
        for table in tables:
            ops = by_model[table.model_name]
            try:
                with self.env.cr.savepoint():
                    table.with_context(powerbi_force_mode='append' if ops == {'create'} else 'full')._sync()
            except Exception as e:  # noqa: BLE001
                table.dataset_id.connection_id._log('Real-time %s' % table.name, False, message=str(e))


class Base(models.AbstractModel):
    _inherit = 'base'

    def _powerbi_track(self, operation):
        if self and self.env.registry.ready and self._name in self.env['powerbi.table']._realtime_models():
            self.env['powerbi.queue']._enqueue(self._name, self.ids, operation)

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if not self._transient and self._name not in ('powerbi.queue', 'powerbi.log'):
            records._powerbi_track('create')
        return records

    def write(self, vals):
        res = super().write(vals)
        if not self._transient and self._name not in ('powerbi.queue', 'powerbi.log'):
            self._powerbi_track('write')
        return res

    def unlink(self):
        if not self._transient and self._name not in ('powerbi.queue', 'powerbi.log'):
            self._powerbi_track('unlink')
        return super().unlink()
