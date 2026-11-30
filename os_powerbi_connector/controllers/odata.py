"""Read-only OData v4 feed of a dataset, for Power BI Desktop ("OData feed"), Excel and other BI tools.

URL: /powerbi/odata/<token>/            service document
     /powerbi/odata/<token>/$metadata   schema
     /powerbi/odata/<token>/<Table>     rows; supports $select, $filter, $orderby, $top, $skip, $count
"""
import json
import re
from xml.sax.saxutils import escape

from urllib.parse import urlencode

from odoo import http
from odoo.http import request

PAGE = 5000
EDM = {'Int64': 'Edm.Int64', 'Double': 'Edm.Double', 'Boolean': 'Edm.Boolean',
       'DateTime': 'Edm.DateTimeOffset', 'String': 'Edm.String'}
OPS = {'eq': '=', 'ne': '!=', 'gt': '>', 'ge': '>=', 'lt': '<', 'le': '<='}
COND = re.compile(r"^\s*(\w+)\s+(eq|ne|gt|ge|lt|le)\s+(.+?)\s*$")


class ODataError(Exception):
    pass


class PowerbiOData(http.Controller):

    def _dataset(self, token):
        if not token or len(token) < 20:
            return None
        return request.env['powerbi.dataset'].sudo().search([('feed_enabled', '=', True), ('feed_token', '=', token)], limit=1)

    def _json(self, data, status=200):
        response = request.make_response(json.dumps(data, default=str), headers=[
            ('Content-Type', 'application/json;odata.metadata=minimal'), ('OData-Version', '4.0')])
        response.status_code = status  # make_response has no status argument before Odoo 16
        return response

    def _error(self, status, message):
        return self._json({'error': {'code': str(status), 'message': message}}, status)

    @staticmethod
    def _entity(name):
        return re.sub(r'\W', '_', name)

    @http.route(['/powerbi/odata/<string:token>', '/powerbi/odata/<string:token>/'], type='http', auth='none',
                methods=['GET'], csrf=False)
    def service(self, token):
        ds = self._dataset(token)
        if not ds:
            return self._error(401, 'Invalid or disabled feed.')
        base = request.httprequest.base_url.rstrip('/') + '/'
        entity_sets = []
        for t in ds.table_ids:
            if t.active and t.kind == 'model':
                name = self._entity(t.name)
                entity_sets.append({'name': name, 'kind': 'EntitySet', 'url': name})
        return self._json({'@odata.context': base + '$metadata', 'value': entity_sets})

    @http.route('/powerbi/odata/<string:token>/$metadata', type='http', auth='none', methods=['GET'], csrf=False)
    def metadata(self, token):
        ds = self._dataset(token)
        if not ds:
            return self._error(401, 'Invalid or disabled feed.')
        types, sets = [], []
        for t in ds.table_ids.filtered(lambda t: t.active and t.kind == 'model'):
            name = self._entity(t.name)
            props = '<Property Name="Id" Type="Edm.Int64" Nullable="false"/>' + ''.join(
                '<Property Name="%s" Type="%s"/>' % (self._entity(c.name), EDM[c.data_type]) for c in t.column_ids)
            types.append('<EntityType Name="%s"><Key><PropertyRef Name="Id"/></Key>%s</EntityType>' % (name, props))
            sets.append('<EntitySet Name="%s" EntityType="Odoo.%s"/>' % (name, name))
        xml = ('<?xml version="1.0" encoding="utf-8"?><edmx:Edmx Version="4.0" xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx">'
               '<edmx:DataServices><Schema Namespace="Odoo" xmlns="http://docs.oasis-open.org/odata/ns/edm">%s'
               '<EntityContainer Name="%s">%s</EntityContainer></Schema></edmx:DataServices></edmx:Edmx>') % (
            ''.join(types), escape(self._entity(ds.name)), ''.join(sets))
        return request.make_response(xml, headers=[('Content-Type', 'application/xml'), ('OData-Version', '4.0')])

    @http.route('/powerbi/odata/<string:token>/<string:entity>', type='http', auth='none', methods=['GET'], csrf=False)
    def rows(self, token, entity, **params):
        ds = self._dataset(token)
        if not ds:
            return self._error(401, 'Invalid or disabled feed.')
        table = ds.table_ids.filtered(lambda t: t.active and t.kind == 'model' and self._entity(t.name) == entity)
        if not table:
            return self._error(404, 'Unknown table %s.' % entity)
        cols = {self._entity(c.name): c for c in table.column_ids}
        try:
            domain = self._domain(params.get('$filter'), cols)
            order = self._order(params.get('$orderby'), cols)
            select = [s.strip() for s in params['$select'].split(',')] if params.get('$select') else None
            top = int(params['$top']) if params.get('$top') else None
            skip = int(params.get('$skip') or 0)
        except (ODataError, ValueError) as e:
            return self._error(400, str(e))
        table = table.with_user(ds.feed_user_id or ds.create_uid)
        Model = table.env[table.model_name]
        domain = table._domain_eval() + domain
        limit = min(top, PAGE) if top is not None else PAGE
        records = Model.with_context(active_test=False).search(domain, order=order, offset=skip, limit=limit)
        rows = table._rows(records)
        out_rows = []
        for row in rows:
            r = {self._entity(k): (v + 'Z' if isinstance(v, str) and k in table._datetime_columns() else v)
                 for k, v in row.items()}
            out_rows.append({k: v for k, v in r.items() if not select or k in select or k == 'Id'})
        base = request.httprequest.base_url.rsplit('/', 1)[0] + '/'
        result = {'@odata.context': base + '$metadata#' + entity, 'value': out_rows}
        if params.get('$count') == 'true':
            result['@odata.count'] = Model.with_context(active_test=False).search_count(domain)
        remaining = (top - len(rows)) if top is not None else None
        if len(rows) == limit and (remaining is None or remaining > 0):
            nxt = dict(params)
            nxt['$skip'] = str(skip + len(rows))
            if remaining is not None:
                nxt['$top'] = str(remaining)
            result['@odata.nextLink'] = request.httprequest.base_url + '?' + urlencode(nxt)
        return self._json(result)

    # ------------------------------------------------------------------ helpers
    def _value(self, raw):
        raw = raw.strip()
        if raw.startswith("'") and raw.endswith("'"):
            return raw[1:-1].replace("''", "'")
        if raw in ('true', 'false'):
            return raw == 'true'
        if raw == 'null':
            return False
        if re.match(r'^\d{4}-\d\d-\d\d', raw):
            return raw.replace('T', ' ').rstrip('Z')[:19]
        try:
            return int(raw)
        except ValueError:
            return float(raw)

    def _path(self, name, cols):
        if name == 'Id':
            return 'id'
        col = cols.get(name)
        if not col:
            raise ODataError('Unknown column %s.' % name)
        path = col.field_path
        if col._field().type == 'many2one' and col.many2one_as == 'name':
            path += '.display_name'
        return path

    def _domain(self, flt, cols):
        if not flt:
            return []
        domain = []
        for part in re.split(r'\s+and\s+', flt.strip(), flags=re.I):
            m = COND.match(part.strip('() '))
            if not m:
                raise ODataError('Only "column op value" conditions joined with "and" are supported: %s' % part)
            domain.append((self._path(m.group(1), cols), OPS[m.group(2)], self._value(m.group(3))))
        return domain

    def _order(self, orderby, cols):
        if not orderby:
            return 'id'
        parts = []
        for item in orderby.split(','):
            name, _sp, direction = item.strip().partition(' ')
            path = self._path(name, cols)
            if '.' in path:
                raise ODataError('Sorting by a related column is not supported: %s' % name)
            parts.append('%s %s' % (path, 'desc' if direction.strip().lower() == 'desc' else 'asc'))
        return ', '.join(parts + ['id'])
