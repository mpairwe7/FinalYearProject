---
name: build-new-taxpayer-compliance-shield
description: Tells a new or dormant taxpayer with no sales which returns are still due and how to file a nil return. Use when a taxpayer asks about nil returns, zero sales or a dormant business.
metadata:
  ura-id: ex-nil-shield-09
  ura-domain: onboarding
  ura-tools: build_new_taxpayer_compliance_shield
---

# New taxpayer compliance

## Steps

1. Identify new company with zero sales and unfiled months
2. Execute build_new_taxpayer_compliance_shield tool
3. Warn of the late-filing penalty the tool returns and provide the nil-return filing steps

## Example

I registered a new company TIN 3 months ago and have made zero sales so far. Do I need to file returns?

```json
{
  "taxpayer_profile": "new_company_zero_sales",
  "unfiled_months": 3
}
```
