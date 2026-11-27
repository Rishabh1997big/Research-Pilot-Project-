# Postmortem: Checkout Outage on 14 February

## Summary

Checkout was unavailable for 47 minutes on 14 February, from 09:12 to 09:59 UTC. About 3,100 customers saw an error page and an estimated 85000 USD of orders was delayed.

## Timeline

- 09:12 The payment service started returning errors after a configuration deploy.
- 09:18 The first alert fired and the on-call engineer Dana acknowledged it.
- 09:31 The team suspected the database and spent 15 minutes checking replicas.
- 09:46 Dana found the wrong connection pool size in the new configuration.
- 09:59 The previous configuration was restored and checkout recovered.

## Root cause

The new configuration set the database connection pool size to 5 instead of 50. Under normal traffic the pool was exhausted within minutes. The change had no automated validation and was reviewed by only one person.

## What went well

The first alert fired within 6 minutes of the failure. Customer support posted a status page update within 20 minutes.

## What went badly

We lost 15 minutes investigating the database because the deploy was not listed on the incident dashboard.

## Action items

- Add validation that rejects a connection pool size below 20. Owner: Marcus. Due 28 February.
- Show recent deploys on the incident dashboard. Owner: Elena. Due 7 March.
- Require two reviewers for production configuration changes. Owner: Priya. Due 21 February.
