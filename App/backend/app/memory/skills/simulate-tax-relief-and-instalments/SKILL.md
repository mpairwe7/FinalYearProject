---
name: simulate-tax-relief-and-instalments
description: Compares the penalty and interest on unpaid tax with voluntary disclosure relief and an instalment plan. Use when a taxpayer asks to have penalties or interest waived, to disclose voluntarily or to pay in instalments.
metadata:
  ura-id: ex-voluntary-disclosure-10
  ura-domain: compliance
  ura-tools: simulate_tax_relief_and_instalments
---

# Tax relief and instalments

## Steps

1. Extract unpaid principal tax, months overdue, pre-audit status, and instalment months
2. Execute simulate_tax_relief_and_instalments tool
3. Compare the penalty and interest exposure with the voluntary-disclosure relief and instalment schedule the tool returns

## Example

I have UGX 10,000,000 in unpaid tax from 4 months ago before any audit notice. How do I waive penalties and pay in 6 instalments?

```json
{
  "principal_tax_ugx": 10000000.0,
  "months_late": 4,
  "voluntary_before_audit_notice": true,
  "instalment_months": 6
}
```
