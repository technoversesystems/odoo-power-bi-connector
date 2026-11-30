import base64
import json
from unittest.mock import patch

from odoo.tests import SavepointCase, tagged


class Raw:
    content = b'PBIX-DATA'


@tagged('post_install', '-at_install')
class TestPowerbiBackup(SavepointCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, powerbi_log_same_cursor=True))
        conn = cls.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        cls.ws = cls.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1'})
        cls.ds = cls.env['powerbi.dataset'].create({'name': 'D', 'workspace_id': cls.ws.id, 'pbi_id': 'd1', 'backup_keep': 2})
        tbl = cls.env['powerbi.table'].create({'dataset_id': cls.ds.id, 'name': 'P',
                                               'model_id': cls.env['ir.model']._get('res.partner').id})
        cls.env['powerbi.column'].create({'table_id': tbl.id, 'field_path': 'name'})

    def test_backup_prune_restore(self):
        for _i in range(3):
            self.ds.action_backup()
        self.assertEqual(len(self.ds.backup_ids), 2)
        res = self.ds.backup_ids[0].action_restore()
        new = self.env['powerbi.dataset'].browse(res['res_id'])
        self.assertIn('restored', new.name)
        self.assertEqual(new.table_ids.column_ids.mapped('field_path'), ['name'])
        self.assertEqual(json.loads(base64.b64decode(self.ds.backup_ids[0].file))['name'], 'D')

    def test_auto_backup_before_schema_update_and_report(self):
        self.ds.backup_auto = True
        with patch.object(type(self.env['powerbi.connection']), '_request', autospec=True, return_value=Raw()):
            self.ds.action_update_schema()
            self.assertEqual(self.ds.backup_ids.reason, 'Before schema update')
            rep = self.env['powerbi.report'].create({'name': 'R', 'workspace_id': self.ws.id, 'pbi_id': 'r1'})
            rep.action_backup()
        self.assertEqual(base64.b64decode(rep.backup_ids.file), b'PBIX-DATA')
