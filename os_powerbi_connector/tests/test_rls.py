from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPowerbiRls(TransactionCase):

    def test_wizard_and_company_rule(self):
        conn = self.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        ws = self.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1'})
        ds = self.env['powerbi.dataset'].create({'name': 'D', 'workspace_id': ws.id, 'pbi_id': 'd1'})
        fact = self.env['powerbi.table'].create({'dataset_id': ds.id, 'name': 'Sales',
                                                 'model_id': self.env['ir.model']._get('res.partner').id})
        report = self.env['powerbi.report'].create({'name': 'R', 'workspace_id': ws.id, 'pbi_id': 'r1',
                                                    'pbi_dataset_id': 'd1'})
        self.env['powerbi.rls.wizard'].create({'dataset_id': ds.id, 'table_id': fact.id, 'filter_column': 'Company',
                                               'identity': 'company', 'auto': False}).action_apply()
        access = ds.table_ids.filtered(lambda t: t.name == 'UserAccess')
        self.assertEqual(sorted(access.column_ids.mapped('name')), ['Company', 'Email', 'Login', 'Name'])
        self.assertIn('LOOKUPVALUE', ds.rls_dax)
        self.assertEqual(report.rls_role, 'OdooUser')
        other = self.env['res.company'].create({'name': 'Other Co'})
        user = self.env['res.users'].create({
            'name': 'M', 'login': 'pbi_m', 'company_id': other.id, 'company_ids': [(6, 0, other.ids)],
            'groups_id': [(4, self.env.ref('os_powerbi_connector.group_powerbi_manager').id)]})
        self.assertFalse(self.env['powerbi.connection'].with_user(user).search([('id', '=', conn.id)]))
