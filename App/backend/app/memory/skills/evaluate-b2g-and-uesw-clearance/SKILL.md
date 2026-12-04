---
name: evaluate-b2g-and-uesw-clearance
description: Sets out the tax clearance, e-invoicing and withholding requirements for a supplier to government. Use when a taxpayer asks about a government contract, public procurement, PPDA, e-GP or IFMS.
metadata:
  ura-id: ex-b2g-uesw-08
  ura-domain: customs
  ura-tools: evaluate_b2g_and_uesw_clearance
---

# Government supplier clearance

## Steps

1. Identify B2G PPDA e-GP / MoFPED IFMS contract value
2. Execute evaluate_b2g_and_uesw_clearance tool
3. State the withholding tax the tool returns and the mandatory TCC + EFRIS e-invoice FDN requirements

## Example

We won a PPDA e-GP government contract worth UGX 50,000,000; what TCC, EFRIS, and IFMS WHT rules apply?

```json
{
  "clearance_domain": "ppda_egp_tcc_and_ifms_wht",
  "amount_ugx": 50000000.0
}
```
