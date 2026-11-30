from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPowerbiDataset(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, powerbi_log_same_cursor=True, powerbi_batch=2))
        conn = cls.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        ws = cls.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1'})
        partner_model = cls.env['ir.model']._get('res.partner')
        cls.p1, cls.p2, cls.p3 = cls.env['res.partner'].create([
            {'name': 'PBI A', 'is_company': True}, {'name': 'PBI B'}, {'name': 'PBI C', 'active': False}])
        cls.p2.parent_id = cls.p1
        cls.ds = cls.env['powerbi.dataset'].create({'name': 'Customers', 'workspace_id': ws.id})
        cls.table = cls.env['powerbi.table'].create({
            'dataset_id': cls.ds.id, 'name': 'Partners', 'model_id': partner_model.id,
            'domain': "[('name', 'like', 'PBI ')]",
            'column_ids': [(0, 0, {'field_path': 'name'}), (0, 0, {'field_path': 'is_company'}),
                           (0, 0, {'field_path': 'parent_id'}),
                           (0, 0, {'field_path': 'parent_id', 'many2one_as': 'name', 'name': 'Parent Name'}),
                           (0, 0, {'field_path': 'country_id.code'}), (0, 0, {'field_path': 'create_date'})],
            'measure_ids': [(0, 0, {'name': 'Partners', 'expression': "COUNTROWS('Partners')", 'format_string': '0'})],
        })

    def calls(self, side_effect=None):
        return patch.object(type(self.env['powerbi.connection']), '_request', autospec=True,
                            side_effect=side_effect or (lambda *a, **k: {'id': 'd1'}))

    def test_schema_types(self):
        cols = {c['name']: c['dataType'] for c in self.table._pbi_schema()['columns']}
        self.assertEqual(cols['Id'], 'Int64')
        self.assertEqual(cols['Is a Company'], 'Boolean')
        self.assertEqual(cols['Parent Name'], 'String')
        self.assertEqual(cols['Country Code'], 'String')
        self.assertEqual(cols['Created on'], 'DateTime')
        self.assertEqual(self.table._pbi_schema()['measures'][0]['formatString'], '0')

    def test_bad_path(self):
        with self.assertRaises(ValidationError):
            self.env['powerbi.column'].create({'table_id': self.table.id, 'field_path': 'parent_id.nope'})

    def test_publish_and_sync_modes(self):
        rel_table = self.env['powerbi.table'].create({
            'dataset_id': self.ds.id, 'name': 'Companies', 'model_id': self.table.model_id.id,
            'domain': "[('is_company', '=', True), ('name', 'like', 'PBI ')]",
            'column_ids': [(0, 0, {'field_path': 'name'})]})
        self.env['powerbi.relationship'].create({'dataset_id': self.ds.id, 'from_table_id': self.table.id,
                                                 'from_column': 'Related Company', 'to_table_id': rel_table.id})
        with self.calls() as req:
            self.ds.action_publish()
        body = req.call_args.kwargs['json']
        self.assertEqual(self.ds.pbi_id, 'd1')
        self.assertEqual(body['defaultMode'], 'Push')
        self.assertEqual(body['relationships'][0]['toTable'], 'Companies')

        rel_table.active = False
        with self.calls() as req:
            mode = self.table._sync()                       # first sync: full, 3 rows (archived too) in batches of 2
        self.assertEqual(mode, 'full')
        methods = [c.args[1] for c in req.call_args_list]
        self.assertEqual(methods, ['DELETE', 'POST', 'POST'])
        rows = req.call_args_list[1].kwargs['json']['rows'] + req.call_args_list[2].kwargs['json']['rows']
        self.assertEqual(len(rows), 3)
        b = next(r for r in rows if r['Id'] == self.p2.id)
        self.assertEqual((b['Related Company'], b['Parent Name'], b['Is a Company']), (self.p1.id, 'PBI A', False))
        self.assertIsNone(b['Country Code'])
        self.assertRegex(b['Created on'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$')

        # last_sync has whole-second precision: move it past the rows written in the same second
        self.table.last_sync = fields.Datetime.now() + timedelta(seconds=2)
        self.env['res.partner'].create({'name': 'PBI D'})
        with self.calls() as req:
            mode = self.table._sync()                       # only a new record: append
        self.assertEqual(mode, 'append')
        self.assertEqual([c.args[1] for c in req.call_args_list], ['POST'])
        self.assertEqual(len(req.call_args.kwargs['json']['rows']), 1)

        self.env.cr.execute("UPDATE res_partner SET write_date = now() + interval '1 hour' WHERE id = %s", [self.p1.id])
        self.env.cache.invalidate()
        with self.calls() as req:
            mode = self.table._sync()                       # an old record changed: full refresh
        self.assertEqual(mode, 'full')
        self.assertEqual(self.table.last_rows, 4)

    def test_add_all_fields(self):
        self.table.action_add_stored_fields()
        paths = self.table.column_ids.mapped('field_path')
        self.assertIn('email', paths)
        self.assertNotIn('child_ids', paths)
        self.assertEqual(paths.count('email'), 1)
        self.assertEqual(len(self.table.column_ids.mapped('name')), len(set(self.table.column_ids.mapped('name'))))
