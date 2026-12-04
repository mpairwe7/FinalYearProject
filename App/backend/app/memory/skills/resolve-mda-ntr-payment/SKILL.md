---
name: resolve-mda-ntr-payment
description: Resolves a government fee paid under a PRN that the receiving agency still shows as unpaid. Use when a taxpayer has paid a PRN and the ministry, department or agency does not reflect the payment.
metadata:
  ura-id: ex-mda-ntr-06
  ura-domain: mda_ntr
  ura-tools: resolve_mda_ntr_payment
---

# Government fee payment not reflecting

## Steps

1. Identify MDA service (MoWT / UDLS driving permit) and PRN state
2. Execute resolve_mda_ntr_payment tool
3. Explain the PRN settlement path (Bank/MoMo -> URA e-Tax Ledger -> MDA webhook) and any refund steps the tool returns

## Example

I paid for my driving permit PRN on Mobile Money, but the UDLS portal still says unpaid.

```json
{
  "service_type": "mowt_driving_permit",
  "prn_status": "paid_not_reflecting_at_mda"
}
```
