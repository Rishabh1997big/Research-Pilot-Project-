# Orders API Reference

Base URL: https://api.acmecloud.example/v2

## Authentication

Send your API key in the Authorization header as a bearer token. Keys expire after 365 days and can be rotated from the dashboard. A request without a valid key returns status 401.

```
curl -H "Authorization: Bearer $API_KEY" https://api.acmecloud.example/v2/orders
```

## Rate limits

| Plan | Requests per minute | Burst |
|---|---|---|
| Free | 60 | 10 |
| Pro | 600 | 100 |
| Enterprise | 6000 | 1000 |

When the limit is exceeded the API returns status 429 and a Retry-After header with the number of seconds to wait.

## Create an order

POST /orders creates an order. The body must include customer_id and at least one item. The maximum number of items in one order is 200. The response contains the new order id and has status 201.

```json
{
  "customer_id": "c_1042",
  "items": [{"sku": "A-17", "quantity": 2}]
}
```

## Cancel an order

DELETE /orders/{id} cancels an order. An order can only be cancelled before it is shipped, otherwise the API returns status 409. Cancelled orders are refunded within 5 business days.

## Pagination

List endpoints return 50 results per page by default and at most 200. Use the cursor value from the previous response to get the next page.
