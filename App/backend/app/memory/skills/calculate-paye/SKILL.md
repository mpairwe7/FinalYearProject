---
name: calculate-paye
description: Works out the PAYE deducted from an employee's pay with the PAYE calculator. Use when a taxpayer asks how much PAYE applies to a salary or wage.
metadata:
  ura-id: ex-paye-calc-01
  ura-domain: domestic_tax
  ura-tools: calculate_paye
---

# PAYE calculation

## Steps

1. Extract gross salary
2. Execute calculate_paye tool
3. Format structured tax bands

## Example

Calculate PAYE on 3,000,000 UGX monthly salary

```json
{
  "monthly_gross": 3000000
}
```

## Notes

Present a table of the bands and end with the net take-home pay.
