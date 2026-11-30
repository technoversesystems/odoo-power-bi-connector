from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

SDK_URL = 'https://cdn.jsdelivr.net/npm/powerbi-client@2.23.1/dist/powerbi.min.js'


class PowerbiWorkspace(models.Model):
    _inherit = 'powerbi.workspace'

    report_ids = fields.One2many('powerbi.report', 'workspace_id')

    def action_sync_reports(self):
        Report = self.env['powerbi.report']
        for ws in self.filtered('pbi_id'):
            conn = ws.connection_id
            found = Report
            for kind, path in (('report', 'reports'), ('dashboard', 'dashboards')):
                for item in conn._request('GET', '/groups/%s/%s' % (ws.pbi_id, path),
                                          operation='Sync %ss of %s' % (kind, ws.name)).get('value', []):
                    vals = {'name': item.get('name') or item.get('displayName'), 'workspace_id': ws.id, 'kind': kind,
                            'pbi_id': item['id'], 'embed_url': item.get('embedUrl'),
                            'pbi_dataset_id': item.get('datasetId')}
                    rec = Report.with_context(active_test=False).search([('workspace_id', '=', ws.id), ('pbi_id', '=', item['id'])], limit=1)
                    if rec:
                        rec.write(dict(vals, active=True))
                    else:
                        rec = Report.create(vals)
                    found |= rec
            (ws.report_ids - found).write({'active': False})
        return True


class PowerbiReport(models.Model):
    _name = 'powerbi.report'
    _description = 'Power BI Report'
    _order = 'name'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    kind = fields.Selection([('report', 'Report'), ('dashboard', 'Dashboard')], default='report', required=True)
    workspace_id = fields.Many2one('powerbi.workspace', required=True, ondelete='cascade')
    connection_id = fields.Many2one(related='workspace_id.connection_id', store=True)
    pbi_id = fields.Char(string='Power BI ID', required=True, readonly=True)
    embed_url = fields.Char(readonly=True)
    pbi_dataset_id = fields.Char(string='Power BI Dataset ID', readonly=True)
    # who may open it
    restrict_access = fields.Boolean(help='Only the users and groups below may open this report.')
    user_ids = fields.Many2many('res.users', string='Allowed Users')
    group_ids = fields.Many2many('res.groups', string='Allowed Groups')
    # row-level security
    rls_role = fields.Char(string='RLS Role', help='Power BI role applied with the Odoo user as identity. Empty: no RLS.')
    rls_identity = fields.Selection([('login', 'Login'), ('email', 'Email'), ('company', 'Company name')],
                                    default='login', string='Identity sent to Power BI')
    # placement in Odoo
    menu_id = fields.Many2one('ir.ui.menu', readonly=True, copy=False)
    parent_menu_id = fields.Many2one('ir.ui.menu', string='Show under menu')
    model_id = fields.Many2one('ir.model', string='Open from records of', ondelete='cascade',
                               help='Adds "Power BI: <report>" to the Action menu of this model, filtered on the record.')
    filter_table = fields.Char(help='Power BI table to filter, e.g. Customers')
    filter_column = fields.Char(help='Power BI column to filter, e.g. Id')
    filter_field = fields.Char(default='id', help='Odoo field of the record whose value is used, e.g. id or ref')
    binding_action_id = fields.Many2one('ir.actions.server', readonly=True, copy=False)
    show_filter_pane = fields.Boolean(default=False)
    view_count = fields.Integer(readonly=True, copy=False)

    # ------------------------------------------------------------------ access
    def _user_can_view(self, user=None):
        self.ensure_one()
        user = user or self.env.user
        if not user.has_group('os_powerbi_connector.group_powerbi_user'):
            return False
        if not self.restrict_access or user.has_group('os_powerbi_connector.group_powerbi_manager'):
            return True
        return user in self.user_ids or bool(self.group_ids & user.groups_id)

    def _identity(self, user):
        return {'login': user.login, 'email': user.email or user.login, 'company': user.company_id.name}[self.rls_identity]

    # ------------------------------------------------------------------ embedding
    def get_embed_config(self, res_model=None, res_id=None):
        """Everything the browser needs to show the report: embed URL, a fresh embed token and filters."""
        self.ensure_one()
        if not self._user_can_view():
            raise AccessError(_('You are not allowed to open the Power BI report "%s".') % self.name)
        report = self.sudo()
        ws, conn = report.workspace_id, report.connection_id
        body = {'accessLevel': 'View'}
        if report.rls_role and report.kind == 'report':
            body['identities'] = [{'username': report._identity(self.env.user), 'roles': [report.rls_role],
                                   'datasets': [report.pbi_dataset_id]}]
        path = '/groups/%s/%ss/%s/GenerateToken' % (ws.pbi_id, report.kind, report.pbi_id)
        token = conn._request('POST', path, json=body, operation='Embed token %s' % report.name)
        filters = []
        if res_model and res_id and report.model_id.model == res_model and report.filter_table and report.filter_column:
            record = self.env[res_model].browse(int(res_id))
            if hasattr(record, 'check_access'):
                record.check_access('read')
            else:  # before Odoo 18
                record.check_access_rights('read')
                record.check_access_rule('read')
            value = record
            for part in (report.filter_field or 'id').split('.'):
                value = value[part]
            if isinstance(value, models.BaseModel):
                value = value.id
            filters = [{'$schema': 'http://powerbi.com/product/schema#basic',
                        'target': {'table': report.filter_table, 'column': report.filter_column},
                        'operator': 'In', 'values': [value], 'filterType': 1}]
        report.view_count += 1
        sdk = self.env['ir.config_parameter'].sudo().get_param('os_powerbi_connector.sdk_url') or SDK_URL
        return {'type': report.kind, 'id': report.pbi_id, 'embedUrl': report.embed_url, 'accessToken': token['token'],
                'expiration': token.get('expiration'), 'filters': filters, 'name': report.name,
                'filterPane': report.show_filter_pane, 'sdkUrl': sdk}

    def _client_action(self, res_model=None, res_id=None, name=None):
        self.ensure_one()
        url = '/powerbi/embed/%d' % self.id
        if res_model and res_id:
            url += '?res_model=%s&res_id=%s' % (res_model, res_id)
        return {'type': 'ir.actions.act_url', 'url': url, 'target': 'new', 'name': name or self.name}

    def action_open(self):
        return self._client_action()

    # ------------------------------------------------------------------ menus and record actions
    def action_create_menu(self):
        for rec in self:
            action = self.env['ir.actions.act_url'].create({
                'name': rec.name, 'url': '/powerbi/embed/%d' % rec.id, 'target': 'new'})
            groups = rec.group_ids if rec.restrict_access and rec.group_ids else self.env.ref('os_powerbi_connector.group_powerbi_user')
            parent = rec.parent_menu_id or self.env.ref('os_powerbi_connector.menu_powerbi_reports')
            vals = {'name': rec.name, 'parent_id': parent.id, 'action': 'ir.actions.act_url,%d' % action.id,
                    'groups_id': [(6, 0, groups.ids)], 'sequence': 50}
            if rec.menu_id:
                rec.menu_id.write(vals)
            else:
                rec.menu_id = self.env['ir.ui.menu'].create(vals)
        return True

    def action_remove_menu(self):
        for rec in self.filtered('menu_id'):
            action = rec.menu_id.action
            rec.menu_id.unlink()
            if action:
                action.unlink()
        return True

    def _sync_binding(self):
        for rec in self:
            if not rec.model_id:
                if rec.binding_action_id:
                    rec.binding_action_id.unlink()
                continue
            vals = {'name': 'Power BI: %s' % rec.name, 'model_id': rec.model_id.id, 'binding_model_id': rec.model_id.id,
                    'binding_view_types': 'form', 'state': 'code',
                    'groups_id': [(6, 0, self.env.ref('os_powerbi_connector.group_powerbi_user').ids)],
                    'code': "action = env['powerbi.report'].browse(%d)._client_action(record._name, record.id, "
                            "'%%s - %%s' %% (env['powerbi.report'].browse(%d).name, record.display_name))" % (rec.id, rec.id)}
            if rec.binding_action_id:
                rec.binding_action_id.write(vals)
            else:
                rec.binding_action_id = self.env['ir.actions.server'].create(vals)

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        recs.filtered('model_id')._sync_binding()
        return recs

    def write(self, vals):
        res = super().write(vals)
        if 'model_id' in vals or 'name' in vals:
            self._sync_binding()
        return res

    def unlink(self):
        self.action_remove_menu()
        self.mapped('binding_action_id').unlink()
        return super().unlink()
