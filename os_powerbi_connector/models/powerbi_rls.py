"""Row-level security helper: a UserAccess table fed from Odoo users, matching DAX role filter, reports wired to the role."""
import re

from odoo import _, fields, models
from odoo.exceptions import UserError

IDENTITY_COLUMN = {'login': 'Login', 'email': 'Email', 'company': 'Company', 'name': 'Name'}


class PowerbiDataset(models.Model):
    _inherit = 'powerbi.dataset'

    rls_dax = fields.Text(string='RLS role filter (DAX)', readonly=True, copy=False,
                          help='Paste into Power BI: Modeling > Manage roles > filter on the table.')


class PowerbiRlsWizard(models.TransientModel):
    _name = 'powerbi.rls.wizard'
    _description = 'Row-Level Security Wizard'

    dataset_id = fields.Many2one('powerbi.dataset', required=True)
    table_id = fields.Many2one('powerbi.table', string='Table to secure', required=True,
                               domain="[('dataset_id', '=', dataset_id)]")
    auto = fields.Boolean(string='Detect from Odoo access rules', default=True,
                          help="Reads the model's record rules and fields: company rules secure by company, "
                               "'own records' rules (user_id) secure by salesperson.")
    filter_column = fields.Char(string='Column in that table', help='Only when not detected automatically.')
    identity = fields.Selection([('login', 'User login'), ('email', 'User email'), ('company', "User's company name"),
                                 ('name', "User's name")], default='company')
    role = fields.Char(string='Role name', default='OdooUser', required=True)
    set_reports = fields.Boolean(string='Apply to reports of this dataset', default=True)

    def _detect(self):
        """[(column name, identity)] from the record rules and fields of the table's model."""
        table, found = self.table_id, []
        if 'ir.rule' in self.env:
            rules = self.env['ir.rule'].sudo().search([('model_id.model', '=', table.model_name)])
            text = ' '.join(rules.mapped('domain_force'))
        else:
            # Odoo 20 keeps record rules in ir.access
            rules = self.env['ir.access'].sudo().search([('model_id.model', '=', table.model_name), ('domain', '!=', False)])
            text = ' '.join(rules.mapped('domain'))
        # fields the rules compare with the current user / company, e.g. ('team_id.member_ids', 'in', user.id)
        by_user = set(re.findall(r"\(\s*'([\w.]+)'\s*,\s*'(?:=|in)'\s*,\s*\[?user\.id", text))
        by_company = set(re.findall(r"\(\s*'([\w.]+)'\s*,\s*'(?:=|in|child_of)'\s*,\s*(?:company_ids|\[?user\.company_id)", text))
        company_fields = {f.split('.')[0] for f in by_company}
        user_fields = {f.split('.')[0] for f in by_user}
        for col in table.column_ids:
            parts = col.field_path.split('.')
            first, last = parts[0], parts[-1]
            if first == 'company_id' or first in company_fields:
                found.append((col.name, 'company'))
            elif first in ('user_id', 'create_uid', 'employee_id') or first in user_fields:
                if len(parts) == 1 or last in ('user_id', 'name', 'create_uid', 'employee_id'):
                    found.append((col.name, 'name'))
        return found

    def action_apply(self):
        self.ensure_one()
        ds = self.dataset_id
        if self.table_id.dataset_id != ds:
            raise UserError('The table does not belong to this dataset.')
        access = ds.table_ids.filtered(lambda t: t.name == 'UserAccess')
        if not access:
            access = self.env['powerbi.table'].create({
                'dataset_id': ds.id, 'name': 'UserAccess', 'sync_mode': 'full',
                'model_id': self.env['ir.model']._get('res.users').id, 'domain': "[('share', '=', False)]"})
        for name, path in (('Login', 'login'), ('Email', 'email'), ('Company', 'company_id.name'), ('Name', 'name')):
            if name not in access.column_ids.mapped('name'):
                self.env['powerbi.column'].create({'table_id': access.id, 'name': name, 'field_path': path,
                                                   'data_type': 'String'})
        pairs = self._detect() if self.auto else [(self.filter_column, self.identity)]
        if not pairs or not all(p[0] for p in pairs):
            raise UserError(_('No company or user column found in this table: add one (e.g. company_id or user_id) '
                              'or untick the automatic detection and name the column.'))
        lines = ['// Role "%s" on table %s (one filter per line, all must hold)' % (self.role, self.table_id.name)]
        for column, identity in pairs:
            key = 'Email' if identity == 'email' else 'Login'
            lines.append('[%s] = LOOKUPVALUE(UserAccess[%s], UserAccess[%s], USERPRINCIPALNAME())'
                         % (column, IDENTITY_COLUMN[identity], key))
        ds.rls_dax = '\n'.join(lines)
        if self.set_reports and ds.pbi_id:
            self.env['powerbi.report'].search([('pbi_dataset_id', '=', ds.pbi_id)]).write(
                {'rls_role': self.role, 'rls_identity': 'email' if self.identity == 'email' else 'login'})
        return {'type': 'ir.actions.act_window', 'res_model': 'powerbi.dataset', 'res_id': ds.id, 'view_mode': 'form'}
