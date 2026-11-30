"""Ask your data: a question in plain words -> DAX written by an LLM -> executed on the dataset -> table + explanation."""
import json
import re

import requests

from odoo import fields, models
from odoo.exceptions import UserError
from odoo.tools import html_escape

MAX_ROWS = 50
COLORS = ('#2563eb', '#16a34a', '#d97706', '#9333ea', '#dc2626')


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _chart_svg(rows):
    """Horizontal bar chart (inline SVG) when the result is one label column plus one or more number columns."""
    if not 1 < len(rows) <= 15:
        return ''
    keys = list(rows[0])
    labels, values = [], []
    for key in keys:
        is_number_column = True
        for row in rows:
            if row.get(key) is not None and not _num(row.get(key)):
                is_number_column = False
                break
        if is_number_column:
            values.append(key)
        else:
            labels.append(key)
    if not labels or not values:
        return ''
    label, value = labels[0], values[0]
    top = max(abs(r.get(value) or 0) for r in rows) or 1
    bars = []
    for i, r in enumerate(rows):
        v = r.get(value) or 0
        width = max(abs(v) / top * 330, 1)
        y = i * 26 + 4
        bars.append('<text x="196" y="%d" text-anchor="end" font-size="12">%s</text>'
                    '<rect x="204" y="%d" width="%.1f" height="18" rx="3" fill="%s"/>'
                    '<text x="%.1f" y="%d" font-size="12">%s</text>' % (
                        y + 14, html_escape(str(r.get(label))[:28]), y, width, COLORS[0], 210 + width, y + 14, html_escape('{:,.2f}'.format(v).rstrip('0').rstrip('.'))))
    return ('<svg viewBox="0 0 640 %d" width="100%%" style="max-width:640px" role="img" aria-label="%s">%s</svg>'
            % (len(rows) * 26 + 8, html_escape(value.strip('[]')), ''.join(bars)))


class PowerbiConnection(models.Model):
    _inherit = 'powerbi.connection'

    ai_url = fields.Char(string='AI endpoint', default='https://api.openai.com/v1/chat/completions',
                         help='Any OpenAI-compatible chat completions URL (OpenAI, Gemini compat, Azure, local gateway).')
    ai_key = fields.Char(string='AI API key', groups='base.group_system')
    ai_model = fields.Char(string='AI model', default='gpt-4o-mini')


class PowerbiAsk(models.Model):
    _name = 'powerbi.ask'
    _description = 'Power BI Question'
    _order = 'id desc'

    question = fields.Char(required=True)
    dataset_id = fields.Many2one('powerbi.dataset', required=True, ondelete='cascade',
                                 domain=[('pbi_id', '!=', False), ('target', '=', 'push')])
    user_id = fields.Many2one('res.users', default=lambda self: self.env.user, readonly=True)
    state = fields.Selection([('draft', 'Not asked'), ('done', 'Answered'), ('error', 'Error')], default='draft', readonly=True)
    dax = fields.Text(string='Generated DAX', help='You can fix the query and press Run Query.')
    explanation = fields.Char(readonly=True)
    result_html = fields.Html(readonly=True, sanitize=False)
    error = fields.Char(readonly=True)

    def _schema_text(self):
        lines = []
        for t in self.dataset_id.table_ids.filtered('active'):
            cols = ', '.join('%s (%s)' % (c.name, c.data_type) for c in t.column_ids)
            meas = ', '.join('%s = %s' % (m.name, m.expression) for m in t.measure_ids)
            lines.append("Table '%s': Id, %s%s" % (t.name, cols, ('. Measures: ' + meas) if meas else ''))
        for r in self.dataset_id.relationship_ids:
            lines.append("Relationship: '%s'[%s] -> '%s'[%s]" % (r.from_table_id.name, r.from_column, r.to_table_id.name, r.to_column))
        return '\n'.join(lines)

    def _llm(self):
        conn = self.dataset_id.connection_id
        if not (conn.sudo().ai_key and conn.ai_url):
            raise UserError('Set the AI endpoint and API key on the Power BI connection first (tab "AI").')
        system = ('You write DAX for a Power BI model. Reply ONLY with JSON {"dax": "...", "explanation": "..."}. '
                  'The dax must be one read-only query starting with EVALUATE (use SUMMARIZECOLUMNS/TOPN/ROW), '
                  'use only the tables and columns listed, and return at most %s rows.\n%s' % (MAX_ROWS, self._schema_text()))
        res = requests.post(conn.ai_url, timeout=60, headers={'Authorization': 'Bearer %s' % conn.sudo().ai_key},
                            json={'model': conn.ai_model, 'temperature': 0,
                                  'messages': [{'role': 'system', 'content': system},
                                               {'role': 'user', 'content': self.question}]})
        if res.status_code >= 400:
            raise UserError('AI service error %s: %s' % (res.status_code, res.text[:200]))
        text = res.json()['choices'][0]['message']['content']
        match = re.search(r'\{.*\}', text, re.S)
        data = json.loads(match.group(0)) if match else {'dax': text}
        return (data.get('dax') or '').strip().strip('`'), data.get('explanation') or ''

    def _run(self):
        ds = self.dataset_id
        if not re.search(r'\bEVALUATE\b', self.dax or '', re.I):
            raise UserError('The query must contain EVALUATE.')
        res = ds.connection_id._request(
            'POST', '%s/%s/executeQueries' % (ds._pbi_path(), ds.pbi_id), operation='Ask: %s' % self.question[:60],
            json={'queries': [{'query': self.dax}], 'serializerSettings': {'includeNulls': True}})
        # answer looks like {"results": [{"tables": [{"rows": [...]}]}]}
        results = res.get('results') or [{}]
        tables = results[0].get('tables') or [{}]
        rows = tables[0].get('rows') or []
        return rows[:MAX_ROWS]

    @staticmethod
    def _table_html(rows):
        if not rows:
            return '<p>No rows returned.</p>'
        keys = list(rows[0])
        head = ''
        for key in keys:
            head += '<th>%s</th>' % html_escape(key.strip('[]'))
        body = ''
        for row in rows:
            cells = ''
            for key in keys:
                value = row.get(key)
                cells += '<td>%s</td>' % html_escape('' if value is None else value)
            body += '<tr>%s</tr>' % cells
        return _chart_svg(rows) + '<table class="table table-sm table-striped"><thead><tr>%s</tr></thead><tbody>%s</tbody></table>' % (head, body)

    def action_run_query(self):
        for rec in self:
            try:
                rec.write({'result_html': rec._table_html(rec._run()), 'state': 'done', 'error': False})
            except UserError as e:
                rec.write({'state': 'error', 'error': str(e.args[0])[:250]})
        return True

    def action_ask(self):
        for rec in self:
            try:
                dax, explanation = rec._llm()
                rec.write({'dax': dax, 'explanation': explanation})
            except UserError as e:
                rec.write({'state': 'error', 'error': str(e.args[0])[:250]})
                continue
            rec.action_run_query()
        return True
