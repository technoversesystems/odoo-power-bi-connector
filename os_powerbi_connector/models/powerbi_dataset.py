import time

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.safe_eval import safe_eval

BATCH = 10000  # Power BI accepts at most 10,000 rows per POST /rows call
TYPE_MAP = {
    'integer': 'Int64', 'many2one': 'Int64', 'float': 'Double', 'monetary': 'Double',
    'boolean': 'Boolean', 'date': 'DateTime', 'datetime': 'DateTime',
}


class PowerbiDataset(models.Model):
    _name = 'powerbi.dataset'
    _description = 'Power BI Dataset'
    _inherit = ['mail.thread']

    name = fields.Char(required=True, tracking=True)
    active = fields.Boolean(default=True)
    workspace_id = fields.Many2one('powerbi.workspace', required=True, ondelete='restrict', tracking=True)
    connection_id = fields.Many2one(related='workspace_id.connection_id', store=True)
    pbi_id = fields.Char(string='Power BI ID', readonly=True, copy=False)
    state = fields.Selection([('draft', 'Draft'), ('published', 'Published')], compute='_compute_state', store=True)
    table_ids = fields.One2many('powerbi.table', 'dataset_id', string='Tables', copy=True)
    relationship_ids = fields.One2many('powerbi.relationship', 'dataset_id', string='Relationships', copy=True)
    last_sync = fields.Datetime(readonly=True, copy=False)

    @api.depends('pbi_id')
    def _compute_state(self):
        for rec in self:
            rec.state = 'published' if rec.pbi_id else 'draft'

    def _pbi_path(self):
        self.ensure_one()
        if not self.workspace_id.pbi_id:
            raise UserError(_('Create or sync the workspace "%s" in Power BI first.') % self.workspace_id.name)
        return '/groups/%s/datasets' % self.workspace_id.pbi_id

    def _pbi_body(self):
        self.ensure_one()
        if not self.table_ids:
            raise UserError(_('Add at least one table.'))
        return {
            'name': self.name, 'defaultMode': 'Push',
            'tables': [t._pbi_schema() for t in self.table_ids],
            'relationships': [r._pbi_schema() for r in self.relationship_ids],
        }

    def action_publish(self):
        for rec in self:
            if rec.pbi_id:
                raise UserError(_('Dataset "%s" is already published; use Update Schema.') % rec.name)
            data = rec.connection_id._request('POST', rec._pbi_path(), json=rec._pbi_body(),
                                              operation='Publish dataset %s' % rec.name)
            rec.pbi_id = data['id']
            rec.table_ids.write({'last_sync': False, 'last_max_id': 0})
        return True

    def action_update_schema(self):
        """Push the current columns and measures of every table (data is kept by Power BI when compatible)."""
        for rec in self:
            rec._check_published()
            for table in rec.table_ids:
                rec.connection_id._request('PUT', '%s/%s/tables/%s' % (rec._pbi_path(), rec.pbi_id, table.name),
                                           json=table._pbi_schema(), operation='Update schema %s.%s' % (rec.name, table.name))
        return True

    def action_sync(self):
        for rec in self:
            rec._check_published()
            for table in rec.table_ids.filtered('active'):
                table._sync()
            rec.last_sync = fields.Datetime.now()
        return True

    def action_unpublish(self):
        for rec in self.filtered('pbi_id'):
            rec.connection_id._request('DELETE', '%s/%s' % (rec._pbi_path(), rec.pbi_id),
                                       operation='Delete dataset %s' % rec.name)
            rec.pbi_id = False
        return True

    def _check_published(self):
        if not self.pbi_id:
            raise UserError(_('Publish the dataset "%s" first.') % self.name)


class PowerbiTable(models.Model):
    _name = 'powerbi.table'
    _description = 'Power BI Table'
    _order = 'sequence, id'
    _sql_constraints = [
        ('name_uniq', 'unique(dataset_id, name)', 'Table names must be unique in a dataset.'),
    ]

    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    dataset_id = fields.Many2one('powerbi.dataset', required=True, ondelete='cascade')
    name = fields.Char(string='Table Name', required=True)
    model_id = fields.Many2one('ir.model', required=True, ondelete='cascade', domain=[('transient', '=', False)])
    model_name = fields.Char(related='model_id.model', string='Model Name')
    domain = fields.Char(default='[]', help='Only records matching this filter are sent.')
    sync_mode = fields.Selection([
        ('smart', 'Smart (append new, full refresh when records changed)'),
        ('append', 'Append new records only'),
        ('full', 'Full refresh every time'),
    ], default='smart', required=True)
    column_ids = fields.One2many('powerbi.column', 'table_id', string='Columns', copy=True)
    measure_ids = fields.One2many('powerbi.measure', 'table_id', string='Measures', copy=True)
    last_sync = fields.Datetime(readonly=True, copy=False)
    last_max_id = fields.Integer(readonly=True, copy=False, help='Highest record id already sent.')
    last_rows = fields.Integer(readonly=True, copy=False)


    @api.onchange('model_id')
    def _onchange_model_id(self):
        if self.model_id and not self.name:
            self.name = self.model_id.name

    def _pbi_schema(self):
        self.ensure_one()
        columns = [{'name': 'Id', 'dataType': 'Int64'}] + [c._pbi_column() for c in self.column_ids]
        schema = {'name': self.name, 'columns': columns}
        if self.measure_ids:
            schema['measures'] = [m._pbi_schema() for m in self.measure_ids]
        return schema

    def _domain_eval(self):
        return safe_eval(self.domain or '[]')

    def _datetime_columns(self):
        return {c.name for c in self.column_ids if c.data_type == 'DateTime'}

    def _records(self, extra_domain=None):
        domain = self._domain_eval() + (extra_domain or [])
        return self.env[self.model_name].with_context(active_test=False).search(domain, order='id')

    def _rows(self, records):
        rows = []
        for rec in records:
            row = {'Id': rec.id}
            for col in self.column_ids:
                row[col.name] = col._value(rec)
            rows.append(row)
        return rows

    def _push(self, records):
        ds = self.dataset_id
        path = '%s/%s/tables/%s/rows' % (ds._pbi_path(), ds.pbi_id, self.name)
        batch = self.env.context.get('powerbi_batch') or BATCH
        for start in range(0, len(records), batch):
            chunk = records[start:start + batch]
            ds.connection_id._request('POST', path, json={'rows': self._rows(chunk)},
                                      operation='Push %s rows to %s.%s' % (len(chunk), ds.name, self.name))

    def _sync(self):
        """Send this table's data. Returns the mode actually used ('full' or 'append')."""
        self.ensure_one()
        ds = self.dataset_id
        started = fields.Datetime.now()
        t0 = time.time()
        mode = self.env.context.get('powerbi_force_mode') or self.sync_mode
        if mode == 'smart':
            changed = self.last_sync and self._records([('id', '<=', self.last_max_id),
                                                        ('write_date', '>', self.last_sync)])
            mode = 'full' if (not self.last_sync or changed) else 'append'
        if mode == 'full':
            ds.connection_id._request('DELETE', '%s/%s/tables/%s/rows' % (ds._pbi_path(), ds.pbi_id, self.name),
                                      operation='Clear %s.%s' % (ds.name, self.name))
            records = self._records()
        else:
            records = self._records([('id', '>', self.last_max_id)])
        self._push(records)
        self.write({'last_sync': started, 'last_rows': len(records),
                    'last_max_id': max(records.ids or [self.last_max_id if mode == 'append' else 0])})
        ds.connection_id._log('Sync %s.%s (%s)' % (ds.name, self.name, mode), True, time.time() - t0, rows=len(records))
        return mode

    def action_sync(self):
        for rec in self:
            rec.dataset_id._check_published()
            rec._sync()
        return True

    def action_add_stored_fields(self):
        """Add a column for every stored, simple field of the model that is not there yet."""
        skip = {'id', 'create_uid', 'write_uid', '__last_update', 'message_main_attachment_id'}
        for rec in self:
            have = set(rec.column_ids.mapped('field_path'))
            fields_ = rec.model_id.field_id.filtered(
                lambda f: f.store and f.name not in skip and f.name not in have
                and f.ttype in ('char', 'text', 'integer', 'float', 'monetary', 'boolean', 'date', 'datetime',
                                'selection', 'many2one'))
            rec.column_ids = [(0, 0, {'field_path': f.name}) for f in fields_.sorted('name')]
        return True


class PowerbiColumn(models.Model):
    _name = 'powerbi.column'
    _description = 'Power BI Column'
    _order = 'sequence, id'

    sequence = fields.Integer(default=10)
    table_id = fields.Many2one('powerbi.table', required=True, ondelete='cascade')
    field_path = fields.Char(required=True, help='Field name or a dotted path such as partner_id.country_id.name. '
                                                 'Computed and related fields work too.')
    name = fields.Char(string='Column Name', compute='_compute_name', store=True, readonly=False)
    data_type = fields.Selection([('Int64', 'Whole number'), ('Double', 'Decimal'), ('Boolean', 'True/False'),
                                  ('DateTime', 'Date/time'), ('String', 'Text')],
                                 compute='_compute_data_type', store=True, readonly=False)
    many2one_as = fields.Selection([('id', 'Record id'), ('name', 'Display name')], default='id',
                                   help='For a relational field: send its id (for relationships) or its name.')

    @api.depends('field_path', 'table_id.model_id')
    def _compute_name(self):
        for col in self:
            field = col._field()
            if field and not col.name:
                col.name = col._auto_name(field)

    @api.depends('field_path', 'many2one_as', 'table_id.model_id')
    def _compute_data_type(self):
        for col in self:
            field = col._field()
            if not field:
                col.data_type = col.data_type or 'String'
                continue
            col.data_type = 'String' if (field.type == 'many2one' and col.many2one_as == 'name') \
                else TYPE_MAP.get(field.type, 'String')

    @api.onchange('field_path')
    def _onchange_field_path(self):
        field = self._field()
        if field:
            self.name = self._auto_name(field)

    def _auto_name(self, field):
        """Field label (or a title made from the path), made unique within the table."""
        name = field.string if '.' not in self.field_path else ' '.join(
            p.replace('_id', '').replace('_', ' ').title() for p in self.field_path.split('.'))
        taken = set((self.table_id.column_ids - self).mapped('name')) | {'Id'}
        base, n = name, 2
        while name in taken:
            name, n = '%s (%s)' % (base, n), n + 1
        return name

    def _field(self):
        """The last field of the path, or False."""
        if not self.field_path or not self.table_id.model_name:
            return False
        model = self.env[self.table_id.model_name]
        field = False
        for part in self.field_path.split('.'):
            field = model._fields.get(part)
            if not field:
                return False
            if field.relational:
                model = self.env[field.comodel_name]
        return field

    @api.constrains('field_path')
    def _check_path(self):
        for col in self:
            if not col._field():
                raise ValidationError(_('"%(path)s" is not a field of %(model)s.') % {
                    'path': col.field_path, 'model': col.table_id.model_name})

    def _pbi_column(self):
        return {'name': self.name, 'dataType': self.data_type}

    def _value(self, record):
        value = record
        for part in self.field_path.split('.'):
            value = value[part] if value else False
        field = self._field()
        if field.type == 'many2one' or isinstance(value, models.BaseModel):
            if not value:
                value = None
            elif self.many2one_as == 'name':
                value = value.display_name
            else:
                value = value.id
        elif field.type in ('date', 'datetime'):
            value = fields.Datetime.to_string(value).replace(' ', 'T') if value else None
            if value and field.type == 'date':
                value = value[:10] + 'T00:00:00'
        elif field.type == 'selection' and value:
            value = dict(field._description_selection(self.env)).get(value, value)
        elif field.type == 'boolean':
            value = bool(value)
        elif value is False:
            value = None
        return value


class PowerbiMeasure(models.Model):
    _name = 'powerbi.measure'
    _description = 'Power BI Measure (DAX)'

    table_id = fields.Many2one('powerbi.table', required=True, ondelete='cascade')
    name = fields.Char(required=True)
    expression = fields.Text(string='DAX Expression', required=True,
                             help="e.g. SUM('Sales Orders'[Total]) or DIVIDE([Margin], [Revenue])")
    format_string = fields.Char(help='e.g. #,0.00 or 0.0%')

    def _pbi_schema(self):
        schema = {'name': self.name, 'expression': self.expression}
        if self.format_string:
            schema['formatString'] = self.format_string
        return schema


class PowerbiRelationship(models.Model):
    _name = 'powerbi.relationship'
    _description = 'Power BI Relationship'

    dataset_id = fields.Many2one('powerbi.dataset', required=True, ondelete='cascade')
    from_table_id = fields.Many2one('powerbi.table', required=True, domain="[('dataset_id', '=', dataset_id)]",
                                    help='The "many" side, e.g. Sales Order Lines.')
    from_column = fields.Char(required=True, help='Column holding the id, e.g. Order.')
    to_table_id = fields.Many2one('powerbi.table', required=True, domain="[('dataset_id', '=', dataset_id)]",
                                  help='The "one" side, e.g. Sales Orders.')
    to_column = fields.Char(required=True, default='Id')
    both_directions = fields.Boolean(string='Filter both ways')

    def _pbi_schema(self):
        return {
            'name': '%s_%s' % (self.from_table_id.name, self.to_table_id.name),
            'fromTable': self.from_table_id.name, 'fromColumn': self.from_column,
            'toTable': self.to_table_id.name, 'toColumn': self.to_column,
            'crossFilteringBehavior': 'BothDirections' if self.both_directions else 'OneDirection',
        }
