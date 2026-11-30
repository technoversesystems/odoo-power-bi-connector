from datetime import date, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

# column spec: (field path, column name, options) — options: 'name' = many2one as display name, 'date' = date only
TEMPLATES = {
    'sales': {
        'label': 'Sales', 'module': 'sale',
        'tables': [
            ('Sales Orders', 'sale.order', "[('state', '=', 'sale')]", [
                ('name', 'Order', ''), ('date_order', 'Order Date', 'date'), ('partner_id', 'Customer Id', ''),
                ('partner_id', 'Customer', 'name'), ('user_id', 'Salesperson', 'name'), ('team_id', 'Sales Team', 'name'),
                ('amount_untaxed', 'Untaxed Amount', ''), ('amount_total', 'Total', ''), ('company_id', 'Company', 'name')],
             [('Revenue', "SUM('Sales Orders'[Untaxed Amount])", '#,0.00'),
              ('Orders', "COUNTROWS('Sales Orders')", '#,0'),
              ('Average Order Value', "DIVIDE([Revenue], [Orders])", '#,0.00')]),
            ('Sales Order Lines', 'sale.order.line', "[('order_id.state', '=', 'sale'), ('display_type', '=', False)]", [
                ('order_id', 'Order Id', ''), ('product_id', 'Product Id', ''), ('product_id', 'Product', 'name'),
                ('product_uom_qty', 'Quantity', ''), ('price_unit', 'Unit Price', ''), ('price_subtotal', 'Subtotal', ''),
                ('order_id.date_order', 'Order Date', 'date')],
             [('Units Sold', "SUM('Sales Order Lines'[Quantity])", '#,0.##')]),
        ],
        'relationships': [('Sales Order Lines', 'Order Id', 'Sales Orders')],
    },
    'purchase': {
        'label': 'Purchase', 'module': 'purchase',
        'tables': [
            ('Purchase Orders', 'purchase.order', "[('state', 'in', ('purchase', 'done'))]", [
                ('name', 'Order', ''), ('date_order', 'Order Date', 'date'), ('partner_id', 'Vendor', 'name'),
                ('user_id', 'Buyer', 'name'), ('amount_untaxed', 'Untaxed Amount', ''), ('amount_total', 'Total', '')],
             [('Spend', "SUM('Purchase Orders'[Untaxed Amount])", '#,0.00')]),
            ('Purchase Order Lines', 'purchase.order.line', "[('order_id.state', 'in', ('purchase', 'done'))]", [
                ('order_id', 'Order Id', ''), ('product_id', 'Product', 'name'), ('product_qty', 'Quantity', ''),
                ('qty_received', 'Received', ''), ('price_subtotal', 'Subtotal', '')], []),
        ],
        'relationships': [('Purchase Order Lines', 'Order Id', 'Purchase Orders')],
    },
    'inventory': {
        'label': 'Inventory', 'module': 'stock',
        'tables': [
            ('Stock On Hand', 'stock.quant', "[('location_id.usage', '=', 'internal')]", [
                ('product_id', 'Product', 'name'), ('product_id.categ_id', 'Category', 'name'),
                ('location_id', 'Location', 'name'), ('quantity', 'Quantity', ''), ('value', 'Value', '')],
             [('Units On Hand', "SUM('Stock On Hand'[Quantity])", '#,0.##')]),
            ('Stock Moves', 'stock.move', "[('state', '=', 'done')]", [
                ('date', 'Date', 'date'), ('product_id', 'Product', 'name'), ('quantity', 'Quantity', ''),
                ('location_id', 'From', 'name'), ('location_dest_id', 'To', 'name'), ('reference', 'Reference', '')], []),
        ],
        'relationships': [],
    },
    'accounting': {
        'label': 'Accounting', 'module': 'account',
        'tables': [
            ('Invoices', 'account.move', "[('state', '=', 'posted'), ('move_type', 'in', ('out_invoice', 'out_refund', 'in_invoice', 'in_refund'))]", [
                ('name', 'Number', ''), ('move_type', 'Type', ''), ('invoice_date', 'Invoice Date', 'date'),
                ('invoice_date_due', 'Due Date', 'date'), ('partner_id', 'Partner', 'name'),
                ('amount_untaxed_signed', 'Untaxed Amount', ''), ('amount_total_signed', 'Total', ''),
                ('amount_residual_signed', 'Amount Due', ''), ('payment_state', 'Payment Status', '')],
             [('Invoiced', "SUM(Invoices[Untaxed Amount])", '#,0.00'),
              ('Outstanding', "SUM(Invoices[Amount Due])", '#,0.00')]),
            ('Journal Items', 'account.move.line', "[('parent_state', '=', 'posted')]", [
                ('date', 'Date', 'date'), ('move_id', 'Entry Id', ''), ('account_id.code', 'Account Code', ''),
                ('account_id', 'Account', 'name'), ('partner_id', 'Partner', 'name'), ('debit', 'Debit', ''),
                ('credit', 'Credit', ''), ('balance', 'Balance', '')],
             [('Net Balance', "SUM('Journal Items'[Balance])", '#,0.00')]),
        ],
        'relationships': [('Journal Items', 'Entry Id', 'Invoices')],
    },
    'pos': {
        'label': 'Point of Sale', 'module': 'point_of_sale',
        'tables': [
            ('POS Orders', 'pos.order', "[('state', 'in', ('paid', 'done', 'invoiced'))]", [
                ('name', 'Order', ''), ('date_order', 'Order Date', 'date'), ('config_id', 'Shop', 'name'),
                ('partner_id', 'Customer', 'name'), ('user_id', 'Cashier', 'name'), ('amount_total', 'Total', '')],
             [('POS Sales', "SUM('POS Orders'[Total])", '#,0.00'), ('Tickets', "COUNTROWS('POS Orders')", '#,0')]),
            ('POS Order Lines', 'pos.order.line', "[('order_id.state', 'in', ('paid', 'done', 'invoiced'))]", [
                ('order_id', 'Order Id', ''), ('product_id', 'Product', 'name'), ('qty', 'Quantity', ''),
                ('price_subtotal_incl', 'Total', '')], []),
        ],
        'relationships': [('POS Order Lines', 'Order Id', 'POS Orders')],
    },
    'hr': {
        'label': 'Employees', 'module': 'hr',
        'tables': [
            ('Employees', 'hr.employee', '[]', [
                ('name', 'Employee', ''), ('department_id', 'Department', 'name'), ('job_title', 'Job Title', ''),
                ('parent_id', 'Manager', 'name'), ('company_id', 'Company', 'name')],
             [('Headcount', 'COUNTROWS(Employees)', '#,0')]),
        ],
        'relationships': [],
    },
}


class PowerbiTemplateWizard(models.TransientModel):
    _name = 'powerbi.template.wizard'
    _description = 'Create Power BI datasets from templates'

    workspace_id = fields.Many2one('powerbi.workspace', required=True)
    template = fields.Selection([(k, v['label']) for k, v in TEMPLATES.items()], required=True, default='sales')
    with_calendar = fields.Boolean(string='Add Calendar table', default=True)
    publish = fields.Boolean(string='Publish and sync now', default=True)

    def _add_columns(self, table, specs):
        model = self.env[table.model_name]
        cols = []
        for path, name, opt in specs:
            m, ok = model, True
            for part in path.split('.'):
                f = m._fields.get(part)
                if not f:
                    ok = False
                    break
                m = self.env[f.comodel_name] if f.relational else m
            if ok:
                cols.append((0, 0, {'field_path': path, 'name': name, 'many2one_as': 'name' if opt == 'name' else 'id',
                                    'date_only': opt == 'date'}))
        table.column_ids = cols

    def action_create(self):
        tpl = TEMPLATES[self.template]
        if tpl['tables'][0][1] not in self.env:
            raise UserError(_('Install the %s app first.') % tpl['label'])
        ds = self.env['powerbi.dataset'].create({'name': 'Odoo %s' % tpl['label'], 'workspace_id': self.workspace_id.id})
        Table = self.env['powerbi.table']
        tables = {}
        for seq, (name, model, domain, cols, measures) in enumerate(tpl['tables']):
            if model not in self.env:
                continue
            t = Table.create({'dataset_id': ds.id, 'sequence': seq, 'name': name, 'domain': domain,
                              'model_id': self.env['ir.model']._get(model).id,
                              'measure_ids': [(0, 0, {'name': n, 'expression': e, 'format_string': f}) for n, e, f in measures]})
            self._add_columns(t, cols)
            tables[name] = t
        rels = [(tables[f], c, tables[to]) for f, c, to in tpl['relationships'] if f in tables and to in tables]
        if self.with_calendar:
            cal = Table.create({'dataset_id': ds.id, 'sequence': 99, 'name': 'Calendar', 'kind': 'calendar'})
            for t in tables.values():
                date_col = t.column_ids.filtered('date_only')[:1]
                if date_col:
                    rels.append((t, date_col.name, cal, 'Date'))
        self.env['powerbi.relationship'].create([{
            'dataset_id': ds.id, 'from_table_id': r[0].id, 'from_column': r[1], 'to_table_id': r[2].id,
            'to_column': r[3] if len(r) > 3 else 'Id'} for r in rels])
        if self.publish:
            ds.action_publish()
            ds.action_sync()
        return {'type': 'ir.actions.act_window', 'res_model': 'powerbi.dataset', 'res_id': ds.id, 'view_mode': 'form'}


class PowerbiTable(models.Model):
    _inherit = 'powerbi.table'

    kind = fields.Selection([('model', 'Odoo model'), ('calendar', 'Calendar (dates)')], default='model', required=True)
    model_id = fields.Many2one(required=False)
    date_from = fields.Date(default=lambda self: date(date.today().year - 3, 1, 1))
    date_to = fields.Date(default=lambda self: date(date.today().year + 1, 12, 31))

    _sql_constraints = [('model_required', "CHECK(kind = 'calendar' OR model_id IS NOT NULL)",
                                        'Pick the Odoo model of the table.')]

    CAL_COLUMNS = [('Date', 'DateTime'), ('Year', 'Int64'), ('Quarter', 'String'), ('Month Number', 'Int64'),
                   ('Month', 'String'), ('Year Month', 'String'), ('Week', 'Int64'), ('Day', 'Int64'),
                   ('Weekday', 'String'), ('Fiscal Year', 'String')]

    def _pbi_schema(self):
        if self.kind != 'calendar':
            return super()._pbi_schema()
        return {'name': self.name, 'columns': [{'name': n, 'dataType': t} for n, t in self.CAL_COLUMNS]}

    def _calendar_rows(self):
        company = self.dataset_id.connection_id.company_id or self.env.company
        last_month = int(getattr(company, 'fiscalyear_last_month', 12) or 12)
        rows, day = [], self.date_from
        while day <= self.date_to:
            fy = day.year + 1 if (last_month != 12 and day.month > last_month) else day.year
            rows.append({'Date': day.isoformat() + 'T00:00:00', 'Year': day.year, 'Quarter': 'Q%d' % ((day.month - 1) // 3 + 1),
                         'Month Number': day.month, 'Month': day.strftime('%B'), 'Year Month': day.strftime('%Y-%m'),
                         'Week': day.isocalendar()[1], 'Day': day.day, 'Weekday': day.strftime('%A'), 'Fiscal Year': 'FY%d' % fy})
            day += timedelta(days=1)
        return rows

    def _sync(self):
        if self.kind != 'calendar':
            return super()._sync()
        ds = self.dataset_id
        path = '%s/%s/tables/%s/rows' % (ds._pbi_path(), ds.pbi_id, self.name)
        ds.connection_id._request('DELETE', path, operation='Clear %s.%s' % (ds.name, self.name))
        rows = self._calendar_rows()
        for start in range(0, len(rows), 10000):
            ds.connection_id._request('POST', path, json={'rows': rows[start:start + 10000]},
                                      operation='Push %s rows to %s.%s' % (len(rows[start:start + 10000]), ds.name, self.name))
        self.write({'last_sync': fields.Datetime.now(), 'last_rows': len(rows)})
        return 'full'


class PowerbiColumn(models.Model):
    _inherit = 'powerbi.column'

    date_only = fields.Boolean(help='Send only the date (no time), to relate the column to a Calendar table.')

    def _value(self, record):
        value = super()._value(record)
        if self.date_only and value:
            value = value[:10] + 'T00:00:00'
        return value


class PowerbiAlert(models.Model):
    _name = 'powerbi.alert'
    _description = 'KPI Alert'
    _inherit = ['mail.thread']

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    model_id = fields.Many2one('ir.model', required=True, ondelete='cascade', domain=[('transient', '=', False)])
    model_name = fields.Char(related='model_id.model', string='Model Name')
    domain = fields.Char(default='[]')
    aggregate = fields.Selection([('count', 'Number of records'), ('sum', 'Sum of a field')], default='count', required=True)
    field_name = fields.Char(string='Field to sum')
    period = fields.Selection([('today', 'Today'), ('week', 'This week'), ('month', 'This month'), ('all', 'All time')],
                              default='today', required=True)
    date_field = fields.Char(default='create_date', help='Date field used for the period.')
    operator = fields.Selection([('<', 'is below'), ('>', 'is above')], default='<', required=True)
    threshold = fields.Float(required=True)
    user_ids = fields.Many2many('res.users', string='Notify', required=True)
    last_value = fields.Float(readonly=True)
    last_alert = fields.Datetime(readonly=True)

    def _period_start(self):
        today = fields.Date.context_today(self)
        return {'today': today, 'week': today - timedelta(days=today.weekday()), 'month': today.replace(day=1),
                'all': None}[self.period]

    def _value(self):
        from odoo.tools.safe_eval import safe_eval
        domain = safe_eval(self.domain or '[]')
        start = self._period_start()
        if start:
            domain.append((self.date_field, '>=', fields.Datetime.to_string(fields.Datetime.to_datetime(start))))
        Model = self.env[self.model_name]
        if self.aggregate == 'count':
            return Model.search_count(domain)
        return sum(Model.search(domain).mapped(self.field_name))

    def action_check(self):
        """Evaluate now; notify once per period when the KPI crosses the threshold."""
        for alert in self:
            value = alert._value()
            alert.last_value = value
            hit = value < alert.threshold if alert.operator == '<' else value > alert.threshold
            start = alert._period_start()
            already = alert.last_alert and (not start or alert.last_alert.date() >= start)
            if hit and not already:
                alert.message_post(
                    body=_('KPI alert "%(name)s": value %(value)s %(op)s %(limit)s.') % {
                        'name': alert.name, 'value': round(value, 2), 'op': dict(alert._fields['operator'].selection)[alert.operator],
                        'limit': alert.threshold},
                    partner_ids=alert.user_ids.partner_id.ids, subtype_xmlid='mail.mt_comment')
                alert.last_alert = fields.Datetime.now()
        return True

    @api.model
    def _cron_check(self):
        self.search([]).action_check()
