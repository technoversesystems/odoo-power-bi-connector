from unittest.mock import patch

from odoo.tests import SavepointCase, tagged


@tagged('post_install', '-at_install')
class TestPowerbiCapacity(SavepointCase):

    def test_capacity_sets_dataset_limit(self):
        env = self.env(context=dict(self.env.context, powerbi_log_same_cursor=True))
        conn = env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})

        def fake(c, method, path, json=None, params=None, operation=None, scope=None, raw=False):
            if path == '/capacities':
                return {'value': [{'id': 'cap1', 'displayName': 'Prod', 'sku': 'P1', 'state': 'Active', 'region': 'West Europe'}]}
            return {'value': [{'id': 'g1', 'name': 'WS', 'capacityId': 'cap1', 'isOnDedicatedCapacity': True}]}
        with patch.object(type(env['powerbi.connection']), '_request', autospec=True, side_effect=fake):
            conn.action_sync_capacities()
            ws = env['powerbi.workspace'].search([('connection_id', '=', conn.id)])
            ds = env['powerbi.dataset'].create({'name': 'D', 'workspace_id': ws.id})
            conn.action_sync_capacities()
        self.assertEqual(ws.capacity_id.sku, 'P1')
        self.assertEqual(ds.size_limit_mb, 25600)

    def test_rls_detects_user_and_company(self):
        env = self.env
        conn = env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        ws = env['powerbi.workspace'].create({'name': 'W', 'connection_id': conn.id, 'pbi_id': 'g'})
        ds = env['powerbi.dataset'].create({'name': 'D', 'workspace_id': ws.id})
        tbl = env['powerbi.table'].create({'dataset_id': ds.id, 'name': 'P', 'model_id': env['ir.model']._get('res.partner').id})
        for path, name in (('company_id.name', 'Company'), ('user_id.name', 'Salesperson'), ('name', 'Name')):
            env['powerbi.column'].create({'table_id': tbl.id, 'field_path': path, 'name': name, 'data_type': 'String'})
        wiz = env['powerbi.rls.wizard'].create({'dataset_id': ds.id, 'table_id': tbl.id})
        self.assertEqual(sorted(wiz._detect()), [('Company', 'company'), ('Salesperson', 'name')])
