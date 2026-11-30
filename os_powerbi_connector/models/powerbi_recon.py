"""Reconciliation: compare Odoo against what Power BI really holds, warn before push-dataset limits."""
import logging

from odoo import api, fields, models

_logger = logging.getLogger(__name__)
SUM_TYPES = ('Double', 'Int64')


class PowerbiRecon(models.Model):
    _name = 'powerbi.recon'
    _description = 'Power BI Reconciliation Result'
    _order = 'checked_at desc, id desc'

    dataset_id = fields.Many2one('powerbi.dataset', required=True, ondelete='cascade')
    table_id = fields.Many2one('powerbi.table', required=True, ondelete='cascade')
    checked_at = fields.Datetime(default=fields.Datetime.now, readonly=True)
    odoo_rows = fields.Integer(readonly=True)
    pbi_rows = fields.Integer(readonly=True)
    row_diff = fields.Integer(compute='_compute_diff', store=True)
    sum_column = fields.Char(readonly=True)
    odoo_sum = fields.Float(readonly=True, digits=(16, 2))
    pbi_sum = fields.Float(readonly=True, digits=(16, 2))
    state = fields.Selection([('ok', 'Match'), ('mismatch', 'Mismatch'), ('fixed', 'Mismatch, re-synced'),
                              ('error', 'Error')], readonly=True)
    capacity = fields.Selection([('ok', 'OK'), ('warn', 'Near limit')], readonly=True)
    message = fields.Char(readonly=True)

    @api.depends('odoo_rows', 'pbi_rows')
    def _compute_diff(self):
        for rec in self:
            rec.row_diff = rec.odoo_rows - rec.pbi_rows


class PowerbiDataset(models.Model):
    _inherit = 'powerbi.dataset'

    recon_ids = fields.One2many('powerbi.recon', 'dataset_id', string='Reconciliation')
    recon_auto = fields.Boolean(string='Daily check', help='Compare row counts and totals every day.')
    recon_autofix = fields.Boolean(string='Re-sync on mismatch', default=True)
    row_limit = fields.Integer(string='Rows limit per table', default=1000000,
                               help='Push datasets keep at most this many rows per table. Warn at 80%.')
    size_limit_mb = fields.Integer(string='Size limit (MB)', default=1024,
                                   help='Capacity of your Power BI licence per dataset (Pro: 1024). Warn at 80%.')
    est_size_mb = fields.Float(string='Estimated size (MB)', compute='_compute_est_size', digits=(16, 1))
    recon_state = fields.Selection([('ok', 'In sync'), ('bad', 'Out of sync')], compute='_compute_recon_state')

    @api.depends('table_ids.last_rows', 'table_ids.column_ids')
    def _compute_est_size(self):
        # ~40 bytes per cell after Power BI compression is a safe rule of thumb
        for ds in self:
            ds.est_size_mb = sum(t.last_rows * (len(t.column_ids) + 1) * 40 for t in ds.table_ids) / 1048576.0

    @api.depends('recon_ids.state', 'recon_ids.checked_at')
    def _compute_recon_state(self):
        for ds in self:
            last = ds.recon_ids[:len(ds.table_ids)]
            if not last:
                ds.recon_state = False
            elif any(r.state in ('mismatch', 'error') for r in last):
                ds.recon_state = 'bad'
            else:
                ds.recon_state = 'ok'

    def action_reconcile(self):
        for ds in self:
            ds._check_published()
            for table in ds.table_ids.filtered('active'):
                table._reconcile()
        return True

    @api.model
    def _cron_reconcile(self):
        for ds in self.search([('recon_auto', '=', True), ('pbi_id', '!=', False)]):
            try:
                with self.env.cr.savepoint():
                    ds.action_reconcile()
            except Exception as e:  # noqa: BLE001 — one failing dataset must not stop the others
                _logger.warning('Power BI reconciliation of %s failed: %s', ds.name, e)


class PowerbiTable(models.Model):
    _inherit = 'powerbi.table'

    def _sum_column(self):
        return self.column_ids.filtered(lambda c: c.data_type in SUM_TYPES and c.field_path)[:1]

    def _dax_scalar(self, expr):
        ds = self.dataset_id
        res = ds.connection_id._request(
            'POST', '%s/%s/executeQueries' % (ds._pbi_path(), ds.pbi_id),
            json={'queries': [{'query': 'EVALUATE ROW("v", %s)' % expr}], 'serializerSettings': {'includeNulls': True}},
            operation='Reconcile %s.%s' % (ds.name, self.name))
        rows = (((res.get('results') or [{}])[0].get('tables') or [{}])[0].get('rows')) or [{}]
        return list(rows[0].values())[0] or 0

    def _reconcile(self):
        self.ensure_one()
        ds = self.dataset_id
        vals = {'dataset_id': ds.id, 'table_id': self.id}
        try:
            records = self._records()
            vals['odoo_rows'] = len(records)
            vals['pbi_rows'] = int(self._dax_scalar("COUNTROWS('%s')" % self.name))
            col = self._sum_column()
            if col:
                vals.update(sum_column=col.name,
                            odoo_sum=sum(float(col._value(r) or 0) for r in records),
                            pbi_sum=float(self._dax_scalar("SUM('%s'[%s])" % (self.name, col.name))))
            same = vals['odoo_rows'] == vals['pbi_rows'] and abs(vals.get('odoo_sum', 0) - vals.get('pbi_sum', 0)) < 0.01
            vals['state'] = 'ok' if same else 'mismatch'
            size_mb = vals['odoo_rows'] * (len(self.column_ids) + 1) * 40 / 1048576.0
            near = vals['odoo_rows'] >= 0.8 * (ds.row_limit or 1e12) or ds.est_size_mb + size_mb >= 0.8 * (ds.size_limit_mb or 1e12)
            vals['capacity'] = 'warn' if near else 'ok'
            if not same and ds.recon_autofix:
                self.with_context(powerbi_force_mode='full')._sync()
                vals['state'] = 'fixed'
        except Exception as e:  # noqa: BLE001 — recorded as an error row so the user sees it
            vals.update(state='error', message=str(e)[:250])
        rec = self.env['powerbi.recon'].create(vals)
        if rec.state in ('mismatch', 'error', 'fixed') or rec.capacity == 'warn':
            ds.connection_id.message_post(body='Reconciliation of "%s.%s": %s (Odoo %s rows, Power BI %s rows)%s' % (
                ds.name, self.name, dict(rec._fields['state'].selection).get(rec.state), rec.odoo_rows, rec.pbi_rows,
                '. Close to the row or size limit!' if rec.capacity == 'warn' else ''))
        return rec
