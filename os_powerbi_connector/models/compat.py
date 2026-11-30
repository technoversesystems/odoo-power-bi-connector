from odoo import models

if not hasattr(models.BaseModel, 'grouped'):
    def grouped(self, key):
        get = key if callable(key) else (lambda r: r[key])
        res = {}
        for rec in self:
            k = get(rec)
            res[k] = res[k] | rec if k in res else rec
        return res
    models.BaseModel.grouped = grouped
