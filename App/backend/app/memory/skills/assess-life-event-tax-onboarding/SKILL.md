---
name: assess-life-event-tax-onboarding
description: Works out what a life event such as a trading licence application means for a person's tax registration. Use when a taxpayer mentions a trading licence, KCCA or IRAS.
metadata:
  ura-id: ex-life-event-07
  ura-domain: onboarding
  ura-tools: assess_life_event_tax_onboarding
---

# Life event tax onboarding

## Steps

1. Identify life event (KCCA/IRAS trading license) and annual turnover
2. Execute assess_life_event_tax_onboarding tool
3. Disclose the presumptive tax position the tool returns and the NIRA NIN pre-flight name-order check

## Example

I am renewing my KCCA trading license on IRAS with annual turnover of UGX 8,000,000.

```json
{
  "life_event": "kcca_iras_trading_license",
  "annual_turnover_ugx": 8000000.0
}
```
