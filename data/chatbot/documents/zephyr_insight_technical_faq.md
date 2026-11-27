# Zephyr Insight: Technical FAQ

**Document version:** 3.7 | **Last updated:** August 18, 2026 | **Audience:** Customers and solution engineers

Zephyr Insight is a cloud-based business intelligence platform made by Zephyr Analytics. This FAQ covers installation, data connections, limits, pricing, and troubleshooting.

---

## 1. Platform Overview

### What is Zephyr Insight?
Zephyr Insight lets teams connect data sources, build dashboards, and schedule reports without writing code. It is hosted on AWS and available in three regions: `us-east-1`, `eu-central-1`, and `ap-south-1`.

### What are the main components?
- **Connect:** the data connector layer, with 45 prebuilt connectors.
- **Canvas:** the drag-and-drop dashboard builder.
- **Pulse:** the alerting engine that sends notifications by email, Slack, or webhook.
- **Atlas:** the data catalog, which tracks lineage and ownership of datasets.

---

## 2. Pricing and Plans

| Plan | Price per user/month | Max users | Data refresh | Support |
|------|---------------------|-----------|--------------|---------|
| Starter | $18 | 10 | Every 24 hours | Email, 48-hour response |
| Business | $45 | 250 | Every 1 hour | Email and chat, 8-hour response |
| Enterprise | Custom quote | Unlimited | Every 5 minutes | 24/7 phone, 1-hour response |

- Annual billing gives a 15% discount on all plans.
- A 21-day free trial is available for the Business plan only. No credit card is required.
- Overage on the Starter plan is not allowed; customers must upgrade to Business.

---

## 3. Data Connections

### Which databases are supported?
PostgreSQL (versions 12 to 16), MySQL 8.0, SQL Server 2019 and 2022, Snowflake, BigQuery, and Amazon Redshift.

### What is the maximum file size for CSV uploads?
CSV uploads are limited to **250 MB** per file. For larger files, use the Amazon S3 connector, which supports files up to 10 GB.

### How do I connect to a database behind a firewall?
Install the **Zephyr Gateway**, a lightweight agent that opens an outbound-only encrypted connection on port **8443**. No inbound firewall rules are required. The Gateway requires 2 CPU cores and 4 GB of RAM.

### Can I use OAuth for connectors?
Yes. Google Sheets, Salesforce, HubSpot, and Microsoft 365 connectors use OAuth 2.0. Database connectors use username and password, or key-pair authentication for Snowflake.

---

## 4. Limits and Quotas

| Resource | Starter | Business | Enterprise |
|----------|---------|----------|------------|
| Dashboards | 25 | 500 | Unlimited |
| Rows per query | 1 million | 20 million | 200 million |
| Scheduled reports | 10 | 200 | 5,000 |
| API calls per minute | 60 | 600 | 6,000 |

If a query exceeds the row limit, it fails with error code `ZI-4102`.

---

## 5. Security and Compliance

- Data is encrypted at rest with AES-256 and in transit with TLS 1.3.
- Zephyr Insight holds SOC 2 Type II and ISO 27001 certifications. It is **not** currently HIPAA-compliant.
- Single sign-on (SAML 2.0) is available on Business and Enterprise plans.
- Audit logs are retained for 13 months.
- Customer data is never used to train machine learning models.

---

## 6. Troubleshooting

### Error `ZI-4102`: Row limit exceeded
Your query returned more rows than your plan allows. Add filters or aggregation, or upgrade your plan.

### Error `ZI-5031`: Gateway offline
The Zephyr Gateway has not sent a heartbeat for more than 3 minutes. Check that the host machine is running and that outbound traffic on port 8443 is allowed. Restart the agent with `zephyr-gateway restart`.

### Error `ZI-3007`: Token expired
The OAuth token for a connector has expired. Go to **Settings > Connections**, select the connector, and click **Reauthorize**.

### Dashboards load slowly. What can I do?
1. Enable **query caching** in Canvas settings (default cache duration is 15 minutes).
2. Reduce the number of widgets per dashboard; more than 30 widgets is not recommended.
3. Use pre-aggregated views in your source database.

---

## 7. API Quick Reference

- **Base URL:** `https://api.zephyrinsight.example/v2`
- **Authentication:** Bearer token in the `Authorization` header. Tokens expire after 60 minutes.
- **Rate limit response:** HTTP `429` with a `Retry-After` header.

```bash
curl -H "Authorization: Bearer $TOKEN" \
  https://api.zephyrinsight.example/v2/dashboards
```

---

## 8. Support Contacts

- **Standard support:** support@zephyrinsight.example
- **Security issues:** security@zephyranalytics.example
- **Status page:** status.zephyrinsight.example
