from unittest.mock import patch

from odoo.tests import SavepointCase, tagged


class Resp:
    def __init__(self, status, data=None, headers=None):
        self.status_code, self._data, self.headers = status, data, headers or {}
        self.content = b'x' if data is not None else b''
        self.text = str(data)

    def json(self):
        return self._data


@tagged('post_install', '-at_install')
class TestPowerbiFabric(SavepointCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, powerbi_log_same_cursor=True))
        conn = cls.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        cls.ws = cls.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1',
                                                      'dedicated_capacity': True})

    def test_eventhouse_kql_and_sync(self):
        calls = []

        def fake(conn, method, path, json=None, operation=None, params=None, scope=None, raw=False):
            calls.append((method, path, json, scope))
            if path.endswith('/eventhouses') and method == 'POST':
                return Resp(202, None, {'Location': 'https://api.fabric.microsoft.com/v1/operations/op1', 'Retry-After': '0'})
            if path.endswith('/operations/op1'):
                return Resp(200, {'status': 'Succeeded'})
            if path.endswith('/operations/op1/result'):
                return {'id': 'eh1', 'displayName': 'Odoo'}
            if path.endswith('/kqlDatabases') and method == 'POST':
                return Resp(201, {'id': 'kdb1'})
            if '/kqlDatabases/kdb1' in path:
                return Resp(200, {'properties': {'queryServiceUri': 'https://abc.kusto.fabric.microsoft.com',
                                                 'databaseName': 'OdooDB'}})
            return {}

        db = self.env['powerbi.kql.database'].create({
            'name': 'OdooDB', 'eventhouse_id': self.env['powerbi.eventhouse'].create({'name': 'Odoo', 'workspace_id': self.ws.id}).id})
        self.env['res.partner'].create([{'name': 'KQL a'}, {'name': "KQL b, \"quoted\""}])
        ds = self.env['powerbi.dataset'].create({'name': 'Fab', 'workspace_id': self.ws.id, 'target': 'kql',
                                                 'kql_database_id': db.id})
        self.env['powerbi.table'].create({'dataset_id': ds.id, 'name': 'Partners', 'model_id': self.env['ir.model']._get('res.partner').id,
                                          'domain': "[('name', 'like', 'KQL ')]",
                                          'column_ids': [(0, 0, {'field_path': 'name', 'name': 'Name'}),
                                                         (0, 0, {'field_path': 'is_company', 'name': 'Company'})]})
        with patch.object(type(self.env['powerbi.connection']), '_request', autospec=True, side_effect=fake), patch('time.sleep'):
            ds.action_publish()
            self.assertEqual((db.eventhouse_id.fabric_id, db.fabric_id, db.query_uri),
                             ('eh1', 'kdb1', 'https://abc.kusto.fabric.microsoft.com'))
            self.assertEqual(ds.state, 'published')
            mgmt = [c for c in calls if c[1].endswith('/v1/rest/mgmt')]
            self.assertIn(".create-merge table ['Partners'] (['Id']:long, ['Name']:string, ['Company']:bool)", mgmt[0][2]['csl'])
            self.assertEqual(mgmt[0][3], 'https://abc.kusto.fabric.microsoft.com/.default')
            calls.clear()
            self.assertEqual(ds.table_ids._sync(), 'full')
        csls = [c[2]['csl'] for c in calls]
        self.assertTrue(csls[0].startswith(".clear table ['Partners'] data"))
        self.assertIn('"KQL b, ""quoted""",false', csls[1])
        self.assertEqual(ds.table_ids.last_rows, 2)
