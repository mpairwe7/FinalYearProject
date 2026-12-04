---
name: resolve-efris-and-account-recovery
description: Explains the EFRIS e-receipt refund for final consumers and how to recover an account after losing the phone, SIM or email it is tied to. Use when a taxpayer asks about the e-receipt refund, a one-time password, or a lost SIM, phone or email.
metadata:
  ura-id: ex-efris-refund-11
  ura-domain: domestic_tax
  ura-tools: resolve_efris_and_account_recovery
---

# EFRIS refund and account recovery

## Steps

1. Identify the EFRIS consumer e-receipt refund scenario and the purchase total for the period
2. Execute resolve_efris_and_account_recovery tool
3. State the purchase threshold and the refund the tool returns

## Example

How does the 5% VAT refund for final consumers who demand EFRIS e-receipts work on UGX 2,360,000 of purchases?

```json
{
  "scenario": "efris_free_channel_and_5pct_refund",
  "thirty_day_ereceipt_purchases_ugx": 2360000.0
}
```
