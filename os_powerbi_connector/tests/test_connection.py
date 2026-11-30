from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import SavepointCase, tagged


class FakeResponse:
    def __init__(self, status=200, data=None, headers=None):
        self.status_code = status
        self._data = data if data is not None else {}
        self.headers = headers or {}
        self.content = b'x' if data is not None else b''
        self.text = str(self._data)

    def json(self):
        return self._data


TOKEN = FakeResponse(200, {'access_token': 'tok', 'expires_in': 3600})


@tagged('post_install', '-at_install')
class TestPowerbiConnection(SavepointCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.conn = cls.env['powerbi.connection'].with_context(powerbi_log_same_cursor=True).create({
            'name': 'Test', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})

    def test_token_cached(self):
        with patch('requests.post', return_value=TOKEN) as post:
            self.assertEqual(self.conn._get_token(), 'tok')
            self.assertEqual(self.conn._get_token(), 'tok')
        self.assertEqual(post.call_count, 1)

    def test_bad_credentials(self):
        bad = FakeResponse(401, {'error_description': 'AADSTS7000215: Invalid client secret'})
        with patch('requests.post', return_value=bad), self.assertRaises(UserError):
            self.conn._get_token()

    def test_sync_workspaces_and_retry(self):
        groups = FakeResponse(200, {'value': [{'id': 'g1', 'name': 'Sales'}, {'id': 'g2', 'name': 'Finance',
                                                                                 'isOnDedicatedCapacity': True}]})
        busy = FakeResponse(429, {}, {'Retry-After': '0'})
        with patch('requests.post', return_value=TOKEN), \
                patch('requests.request', side_effect=[busy, groups, FakeResponse(200, {'value': [{'id': 'g1', 'name': 'Sales 2'}]})]), \
                patch('time.sleep'):
            self.conn.action_sync_workspaces()
            self.assertEqual(sorted(self.conn.workspace_ids.mapped('name')), ['Finance', 'Sales'])
            self.assertTrue(self.conn.workspace_ids.filtered(lambda w: w.pbi_id == 'g2').dedicated_capacity)
            log = self.env['powerbi.log'].search([('connection_id', '=', self.conn.id)], limit=1)
            self.assertEqual((log.status, log.attempts), ('ok', 2))
            # second sync: renamed + removed workspace is archived
            self.conn.action_sync_workspaces()
            self.assertEqual(self.conn.workspace_ids.mapped('name'), ['Sales 2'])

    def test_test_connection_error_is_notified(self):
        with patch('requests.post', return_value=TOKEN), \
                patch('requests.request', return_value=FakeResponse(403, {'error': 'Forbidden'})):
            action = self.conn.with_context(powerbi_log_same_cursor=True).action_test_connection()
        self.assertEqual(action['params']['type'], 'danger')
        self.assertEqual(self.conn.state, 'error')

    def test_create_workspace(self):
        ws = self.env['powerbi.workspace'].create({'name': 'New', 'connection_id': self.conn.id})
        with patch('requests.post', return_value=TOKEN), \
                patch('requests.request', return_value=FakeResponse(200, {'id': 'g9', 'name': 'New'})) as req:
            ws.action_create_in_powerbi()
        self.assertEqual(ws.pbi_id, 'g9')
        self.assertIn('workspaceV2=True', req.call_args[0][1])
