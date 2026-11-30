# Deployment Runbook

How we ship changes to production safely.

## Pre-deploy checks

Before starting a deploy, confirm that the main branch is green in CI and that no incident is open. The deploy window is Tuesday to Thursday between 10:00 and 16:00 UTC; deploys on Friday require approval from the engineering director. Check the error budget dashboard: if more than 80 percent of the monthly error budget is used, only fixes may ship. Announce the deploy in the #releases channel at least 15 minutes before it begins, and name the person who will watch the dashboards. Database migrations must be reviewed by a second engineer and must be backward compatible with the previous release, because the old version keeps running for a few minutes during the rollout.

## Rolling out

### Canary stage

The canary receives 5 percent of traffic for 20 minutes. Promote only if the error rate stays below 0.5 percent and the p95 latency does not grow by more than 10 percent.

### Full rollout

After the canary passes, traffic moves to 25, 50 and 100 percent in steps of 10 minutes each. The deploy tool pauses automatically if an alert fires. Never skip a step even if the previous one looked healthy, because some problems only appear under higher load.

## Rollback

To roll back, run the rollback command from the deploy tool and select the previous release. A rollback takes about 6 minutes. Always roll back first and investigate afterwards. Database migrations are never rolled back automatically; the on-call engineer decides with the database owner whether a forward fix is safer. After a rollback, open an incident ticket within 30 minutes and tag it with the release number.

## Hotfixes

A hotfix may skip the canary stage only with approval from the incident commander. It must still pass CI and have one reviewer. Hotfixes are merged to main first and then cherry-picked, never the other way round. The hotfix branch is named hotfix/ followed by the ticket number.
