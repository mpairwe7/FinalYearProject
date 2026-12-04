---
name: calculate-vat
description: Works out the VAT on an amount, VAT-inclusive or VAT-exclusive, with the VAT calculator. Use when a taxpayer asks how much VAT applies to a price or a sale.
metadata:
  ura-id: ex-vat-calc-02
  ura-domain: domestic_tax
  ura-tools: calculate_vat
---

# VAT calculation

## Steps

1. Extract net amount
2. Execute calculate_vat tool
3. Quote Value Added Tax Act citation

## Example

What is the VAT on 50,000,000 UGX?

```json
{
  "amount": 50000000
}
```

## Notes

Present the net amount, the VAT and the VAT-inclusive amount.
