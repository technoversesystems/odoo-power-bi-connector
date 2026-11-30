# Power BI Connector Pro

Odoo ⇄ Microsoft Power BI connector by Technoverse Systems (license OPL-1).
Supported: Odoo 17, 18, 19 (tested), 20 (ported, not tested). Python dependency: `requests`.

## 1. Connect (10 minutes)
1. **Azure:** portal.azure.com → *Microsoft Entra ID* → *App registrations* → *New registration*. Note the **Tenant ID** and **Application (client) ID**; create a **client secret** (Certificates & secrets).
2. **Power BI tenant settings** (app.powerbi.com → Settings → Admin portal → Tenant settings): enable *Service principals can use Power BI APIs* and add the app (or a security group containing it). For embedding and datasets also add the app as **Member/Admin** of each workspace.
3. **Odoo:** *Power BI → Configuration → Connections → New*: paste the three values → **Test Connection**, then **Sync Workspaces** (and **Sync Capacities** for Premium / Fabric).

## 2. First dataset
*Power BI → Create from Template* (Sales, Inventory, …) or *Datasets → New* (pick models and fields). **Publish**, then **Sync Data Now**. Turn on *Schedule* or *Real-time* on the dataset to keep it current.
In Power BI Desktop use **Get data → OData feed** with the feed link of the dataset if you prefer to build reports locally.

## 3. Reports in Odoo
*Reports → All Reports → Sync* to list reports of a workspace. Open one to view it inside Odoo; **Add to Menu** or *Add to Action menu* to open it from records filtered on that record. Restrict by users or groups.

## 4. Row-level security
Dataset → **Row-Level Security**: pick the fact table; the wizard reads Odoo record rules, adds a `UserAccess` table, and prints the DAX filter. In Power BI Desktop: *Modeling → Manage roles*, create the role, paste the filter, publish. The report role name is already set in Odoo.

## 5. Ask Your Data
On the connection, tab **AI**: endpoint (any OpenAI-compatible chat URL), model, API key. Then *Power BI → Ask Your Data*.

## 6. Keep it trustworthy
- **Reconciliation:** enable *Daily check* on the dataset; mismatches are re-synced and posted on the connection.
- **Capacity / size:** *Sync Capacities* sets size limits from the SKU; warnings appear at 80%.
- **Backups:** *Back Up Setup* / weekly auto-backup; restore creates a new dataset.
- **Alerts:** *KPI Alerts* can notify Odoo users, Teams / Slack / Discord, WhatsApp Cloud API or any webhook.

## Known limits
- Power BI's API cannot create RLS roles: paste the generated DAX once in Power BI Desktop.
- Size is an estimate unless limits come from a synced capacity. WhatsApp free-text works inside the 24 h customer-service window (otherwise use an approved template via a webhook).
- Embedded view needs internet access to the Power BI service.
